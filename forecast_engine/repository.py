"""PostgreSQL data access for citation verification and paper-only RiskController writes."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ingestor.guards import assert_paper_only_portfolio_write, scan_for_broker_keys

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore
    dict_row = None  # type: ignore


class ForecastRepository:
    """Reads evidence_cards / portfolio_state and writes paper-only portfolio actions."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or os.environ.get(
            "DATABASE_URL",
            "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
        )

    def _connect(self) -> Any:
        if psycopg is None:
            raise RuntimeError("psycopg is required for PostgreSQL access")
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def fetch_evidence_cards_by_ids(self, card_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Query evidence_cards for citation metadata keyed by card_id."""
        clean_ids = [str(cid) for cid in card_ids if cid]
        if not clean_ids:
            return {}

        sql = """
            SELECT
                card_id::text AS card_id,
                source_type,
                source_url,
                retrieval_time,
                page_or_para,
                raw_passage,
                status
            FROM evidence_cards
            WHERE card_id::text = ANY(%(card_ids)s)
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, {"card_ids": clean_ids})
                rows: dict[str, dict[str, Any]] = {}
                for row in cur.fetchall():
                    item = dict(row)
                    if isinstance(item.get("retrieval_time"), datetime):
                        item["retrieval_time"] = item["retrieval_time"].isoformat()
                    rows[item["card_id"]] = item
                return rows

    def fetch_open_portfolio_positions(self) -> list[dict[str, Any]]:
        """Read all open simulated positions from portfolio_state."""
        sql = """
            SELECT
                position_id::text AS position_id,
                ticker,
                position_pct::float8 AS position_pct,
                sector,
                entry_price::float8 AS entry_price,
                entry_date,
                status,
                simulated,
                broker_mode,
                reason,
                audit_metadata
            FROM portfolio_state
            WHERE status = 'open' AND simulated = TRUE
            ORDER BY entry_date ASC
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                results: list[dict[str, Any]] = []
                for row in cur.fetchall():
                    item = dict(row)
                    if isinstance(item.get("entry_date"), datetime):
                        item["entry_date"] = item["entry_date"].isoformat()
                    results.append(item)
                return results

    def is_crisis_mode_active(self) -> bool:
        """Read global_state crisis_mode flag from PostgreSQL."""
        sql = "SELECT value_json FROM global_state WHERE key = 'crisis_mode'"
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                row = cur.fetchone()
                if row is None:
                    return False
                val = row["value_json"] or {}
                return bool(val.get("active", False))

    def apply_portfolio_writes(
        self,
        *,
        close_position_ids: Sequence[str] = (),
        new_positions: Sequence[Mapping[str, Any]] = (),
        reason: str,
        headers: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Atomically close superseded rows and insert new simulated=True portfolio_state rows."""
        if not close_position_ids and not new_positions:
            return []

        validated_inserts: list[dict[str, Any]] = []
        any_key_violation = False
        for pos in new_positions:
            payload = dict(pos)
            payload["simulated"] = True
            payload["broker_mode"] = "PAPER_ONLY"
            validated = assert_paper_only_portfolio_write(payload, headers=headers, env=env)
            if scan_for_broker_keys(payload=validated, headers=headers, env=env):
                any_key_violation = True
            validated_inserts.append(validated)

        insert_sql = """
            INSERT INTO portfolio_state (
                ticker, position_pct, sector, entry_price,
                entry_date, status, simulated, broker_mode, reason, audit_metadata
            )
            VALUES (
                %(ticker)s, %(position_pct)s, %(sector)s, %(entry_price)s,
                %(entry_date)s, %(status)s, %(simulated)s, %(broker_mode)s, %(reason)s, %(audit_metadata)s::jsonb
            )
            RETURNING
                position_id::text AS position_id,
                ticker,
                position_pct::float8 AS position_pct,
                sector,
                entry_price::float8 AS entry_price,
                entry_date,
                status,
                simulated,
                broker_mode,
                reason,
                audit_metadata
        """

        written_rows: list[dict[str, Any]] = []
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT set_config('app.broker_api_key_detected', %s, TRUE)",
                    ("true" if any_key_violation else "false",),
                )
                if close_position_ids:
                    cur.execute(
                        """
                        UPDATE portfolio_state
                        SET status = 'closed', reason = %(reason)s
                        WHERE position_id::text = ANY(%(ids)s)
                          AND simulated = TRUE
                        """,
                        {"ids": [str(pid) for pid in close_position_ids], "reason": reason},
                    )
                for item in validated_inserts:
                    params = {
                        "ticker": item["ticker"],
                        "position_pct": item["position_pct"],
                        "sector": item["sector"],
                        "entry_price": item["entry_price"],
                        "entry_date": item.get("entry_date") or datetime.now(timezone.utc),
                        "status": item.get("status", "open"),
                        "simulated": True,
                        "broker_mode": "PAPER_ONLY",
                        "reason": item.get("reason") or reason,
                        "audit_metadata": json.dumps(item.get("audit_metadata") or {"reason": reason}),
                    }
                    cur.execute(insert_sql, params)
                    row = dict(cur.fetchone())
                    if isinstance(row.get("entry_date"), datetime):
                        row["entry_date"] = row["entry_date"].isoformat()
                    written_rows.append(row)
            conn.commit()
        return written_rows
