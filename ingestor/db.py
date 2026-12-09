"""PostgreSQL repository layer for evidence_cards, portfolio_state, and verification_queue."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

from ingestor.guards import assert_paper_only_portfolio_write, scan_for_broker_keys

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore
    dict_row = None  # type: ignore


class DatabaseManager:
    """Thin psycopg3 repository enforcing safe reads and paper-only writes."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def _connect(self) -> Any:
        if psycopg is None:
            raise RuntimeError("psycopg is not installed in the current Python environment")
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def healthcheck(self) -> bool:
        """Return True if PostgreSQL is reachable."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                row = cur.fetchone()
                return bool(row and row["ok"] == 1)

    def insert_evidence_cards(self, cards: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Persist extracted (including quarantined status='injected') evidence cards."""
        if not cards:
            return []

        inserted: list[dict[str, Any]] = []
        sql = """
            INSERT INTO evidence_cards (
                card_id, source_type, source_url, source_hash,
                retrieval_time, page_or_para, raw_passage,
                claim_tag, status, agent_notes
            )
            VALUES (
                %(card_id)s, %(source_type)s, %(source_url)s, %(source_hash)s,
                %(retrieval_time)s, %(page_or_para)s, %(raw_passage)s,
                %(claim_tag)s, %(status)s, %(agent_notes)s
            )
            RETURNING
                card_id::text, source_type, source_url, source_hash,
                retrieval_time, page_or_para, raw_passage,
                claim_tag, status, agent_notes
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                for card in cards:
                    params = {
                        "card_id": str(card.get("card_id") or uuid.uuid4()),
                        "source_type": card["source_type"],
                        "source_url": card["source_url"],
                        "source_hash": card["source_hash"],
                        "retrieval_time": card.get("retrieval_time") or datetime.now(timezone.utc),
                        "page_or_para": card["page_or_para"],
                        "raw_passage": card["raw_passage"],
                        "claim_tag": card.get("claim_tag"),
                        "status": card.get("status", "unverified"),
                        "agent_notes": card.get("agent_notes"),
                    }
                    cur.execute(sql, params)
                    row = dict(cur.fetchone())
                    if isinstance(row.get("retrieval_time"), datetime):
                        row["retrieval_time"] = row["retrieval_time"].isoformat()
                    inserted.append(row)
            conn.commit()
        return inserted

    def fetch_safe_evidence_cards(
        self,
        *,
        limit: int = 100,
        source_hash: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read non-injected evidence cards via safe_evidence_cards view ONLY."""
        if status == "injected":
            raise PermissionError("Quarantined status='injected' cards cannot be passed to downstream callers")

        clauses = ["status != 'injected'"]
        params: dict[str, Any] = {"limit": max(1, min(limit, 500))}

        if source_hash:
            clauses.append("source_hash = %(source_hash)s")
            params["source_hash"] = source_hash
        if status:
            clauses.append("status = %(status)s")
            params["status"] = status

        where_sql = " AND ".join(clauses)
        query = f"""
            SELECT
                card_id::text, source_type, source_url, source_hash,
                retrieval_time, page_or_para, raw_passage,
                claim_tag, status, agent_notes
            FROM safe_evidence_cards
            WHERE {where_sql}
            ORDER BY retrieval_time DESC
            LIMIT %(limit)s
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(query, params)
                rows = [dict(r) for r in cur.fetchall()]
                for r in rows:
                    if isinstance(r.get("retrieval_time"), datetime):
                        r["retrieval_time"] = r["retrieval_time"].isoformat()
                return rows

    def insert_portfolio_position(
        self,
        position: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Insert a paper-only portfolio_state row after app-layer & DB-trigger validation."""
        validated = assert_paper_only_portfolio_write(position, headers=headers, env=env)
        key_violations = scan_for_broker_keys(payload=validated, headers=headers, env=env)

        sql = """
            INSERT INTO portfolio_state (
                ticker, position_pct, sector, entry_price,
                entry_date, status, simulated, broker_mode, reason, audit_metadata
            )
            VALUES (
                %(ticker)s, %(position_pct)s, %(sector)s, %(entry_price)s,
                %(entry_date)s, %(status)s, %(simulated)s, %(broker_mode)s, %(reason)s, %(audit_metadata)s::jsonb
            )
            RETURNING
                position_id::text, ticker, position_pct::float8, sector,
                entry_price::float8, entry_date, status, simulated, broker_mode, reason, audit_metadata
        """
        params = {
            "ticker": validated["ticker"],
            "position_pct": validated["position_pct"],
            "sector": validated["sector"],
            "entry_price": validated["entry_price"],
            "entry_date": validated.get("entry_date") or datetime.now(timezone.utc),
            "status": validated.get("status", "open"),
            "simulated": True,
            "broker_mode": "PAPER_ONLY",
            "reason": validated.get("reason"),
            "audit_metadata": json.dumps(validated.get("audit_metadata") or {"upstox_mode": "READ_ONLY"}),
        }
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT set_config('app.broker_api_key_detected', %s, TRUE)",
                    ("true" if key_violations else "false",),
                )
                cur.execute(sql, params)
                row = dict(cur.fetchone())
                if isinstance(row.get("entry_date"), datetime):
                    row["entry_date"] = row["entry_date"].isoformat()
            conn.commit()
        return row

    def insert_audit_log(
        self,
        *,
        event: str,
        file_hash: str | None,
        detected_string: str | None,
        action: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Insert a security/defense audit event into audit_log."""
        sql = """
            INSERT INTO audit_log (event, file_hash, detected_string, action, details)
            VALUES (%(event)s, %(file_hash)s, %(detected_string)s, %(action)s, %(details)s::jsonb)
            RETURNING audit_id::text, event, file_hash, detected_string, action, details, created_at
        """
        params = {
            "event": event,
            "file_hash": file_hash,
            "detected_string": detected_string,
            "action": action,
            "details": json.dumps(dict(details or {})),
        }
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                row = dict(cur.fetchone())
                if isinstance(row.get("created_at"), datetime):
                    row["created_at"] = row["created_at"].isoformat()
            conn.commit()
        return row

    def insert_verification_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        """Queue a headline/URL in verification_queue for official-source matching."""
        sql = """
            INSERT INTO verification_queue (
                raw_headline, source_url, check_status,
                official_source_matched, source_hash
            )
            VALUES (
                %(raw_headline)s, %(source_url)s, %(check_status)s,
                %(official_source_matched)s, %(source_hash)s
            )
            RETURNING
                event_id::text, raw_headline, source_url, check_status,
                official_source_matched, source_hash, created_at, updated_at
        """
        params = {
            "raw_headline": event["raw_headline"],
            "source_url": event["source_url"],
            "check_status": event.get("check_status", "pending"),
            "official_source_matched": bool(event.get("official_source_matched", False)),
            "source_hash": event.get("source_hash"),
        }
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                row = dict(cur.fetchone())
                for ts_col in ("created_at", "updated_at"):
                    if isinstance(row.get(ts_col), datetime):
                        row[ts_col] = row[ts_col].isoformat()
            conn.commit()
        return row

    def insert_audit_log(
        self,
        *,
        event: str,
        file_hash: str | None,
        detected_string: str | None,
        action: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Insert a security/defense audit event into audit_log."""
        sql = """
            INSERT INTO audit_log (event, file_hash, detected_string, action, details)
            VALUES (%(event)s, %(file_hash)s, %(detected_string)s, %(action)s, %(details)s::jsonb)
            RETURNING audit_id::text, event, file_hash, detected_string, action, details, created_at
        """
        params = {
            "event": event,
            "file_hash": file_hash,
            "detected_string": detected_string,
            "action": action,
            "details": json.dumps(dict(details or {})),
        }
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                row = dict(cur.fetchone())
                if isinstance(row.get("created_at"), datetime):
                    row["created_at"] = row["created_at"].isoformat()
            conn.commit()
        return row
