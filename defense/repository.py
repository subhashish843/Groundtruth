"""PostgreSQL repository for global_state, verification_queue, and audit_log."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore
    dict_row = None  # type: ignore


class DefenseRepository:
    """Data layer for crisis state, cross-verification queue, and poison audit logs."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or os.environ.get(
            "DATABASE_URL",
            "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
        )

    def _connect(self) -> Any:
        if psycopg is None:
            raise RuntimeError("psycopg is required for PostgreSQL access")
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def get_crisis_state(self) -> dict[str, Any]:
        """Fetch current crisis_mode JSON from global_state."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT value_json, updated_at FROM global_state WHERE key = 'crisis_mode'"
                )
                row = cur.fetchone()
                if row is None:
                    return {"active": False, "event_id": None, "headline": None, "source_url": None}
                val = dict(row["value_json"] or {})
                if isinstance(row.get("updated_at"), datetime):
                    val["updated_at"] = row["updated_at"].isoformat()
                return val

    def is_crisis_mode_active(self) -> bool:
        return bool(self.get_crisis_state().get("active", False))

    def set_crisis_mode(
        self,
        *,
        active: bool,
        event_id: str | None = None,
        headline: str | None = None,
        source_url: str | None = None,
    ) -> dict[str, Any]:
        """Upsert crisis_mode in PostgreSQL global_state table."""
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "active": bool(active),
            "event_id": event_id,
            "headline": headline,
            "source_url": source_url,
            "triggered_at": now_iso if active else None,
            "resolved_at": None if active else now_iso,
        }
        sql = """
            INSERT INTO global_state (key, value_json, updated_at)
            VALUES ('crisis_mode', %(value_json)s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE
            SET value_json = EXCLUDED.value_json,
                updated_at = NOW()
            RETURNING key, value_json, updated_at
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, {"value_json": json.dumps(payload)})
                row = dict(cur.fetchone())
                if isinstance(row.get("updated_at"), datetime):
                    row["updated_at"] = row["updated_at"].isoformat()
            conn.commit()
        return row

    def insert_verification_event(
        self,
        *,
        raw_headline: str,
        source_url: str,
        source_hash: str | None = None,
        check_status: str = "pending",
        official_source_matched: bool = False,
    ) -> dict[str, Any]:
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
                event_id::text AS event_id, raw_headline, source_url, check_status,
                official_source_matched, source_hash, secondary_sources, resolution_notes,
                created_at, updated_at
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    {
                        "raw_headline": raw_headline,
                        "source_url": source_url,
                        "check_status": check_status,
                        "official_source_matched": official_source_matched,
                        "source_hash": source_hash,
                    },
                )
                row = dict(cur.fetchone())
                for col in ("created_at", "updated_at"):
                    if isinstance(row.get(col), datetime):
                        row[col] = row[col].isoformat()
            conn.commit()
        return row

    def get_verification_event(self, event_id: str) -> dict[str, Any] | None:
        sql = """
            SELECT
                event_id::text AS event_id, raw_headline, source_url, check_status,
                official_source_matched, source_hash, secondary_sources, resolution_notes,
                created_at, updated_at
            FROM verification_queue
            WHERE event_id::text = %(event_id)s
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, {"event_id": str(event_id)})
                row = cur.fetchone()
                if row is None:
                    return None
                return dict(row)

    def update_verification_event(
        self,
        event_id: str,
        *,
        check_status: str,
        official_source_matched: bool,
        source_hash: str | None = None,
        secondary_sources: Sequence[Mapping[str, Any]] | None = None,
        resolution_notes: str | None = None,
    ) -> dict[str, Any]:
        sql = """
            UPDATE verification_queue
            SET check_status = %(check_status)s,
                official_source_matched = %(official_source_matched)s,
                source_hash = COALESCE(%(source_hash)s, source_hash),
                secondary_sources = COALESCE(%(secondary_sources)s::jsonb, secondary_sources),
                resolution_notes = COALESCE(%(resolution_notes)s, resolution_notes)
            WHERE event_id::text = %(event_id)s
            RETURNING
                event_id::text AS event_id, raw_headline, source_url, check_status,
                official_source_matched, source_hash, secondary_sources, resolution_notes,
                created_at, updated_at
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    {
                        "event_id": str(event_id),
                        "check_status": check_status,
                        "official_source_matched": official_source_matched,
                        "source_hash": source_hash,
                        "secondary_sources": (
                            json.dumps(list(secondary_sources))
                            if secondary_sources is not None
                            else None
                        ),
                        "resolution_notes": resolution_notes,
                    },
                )
                row = dict(cur.fetchone())
                for col in ("created_at", "updated_at"):
                    if isinstance(row.get(col), datetime):
                        row[col] = row[col].isoformat()
            conn.commit()
        return row

    def count_pending_verifications(self) -> int:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) AS cnt FROM verification_queue WHERE check_status = 'pending'")
                row = cur.fetchone()
                return int(row["cnt"]) if row else 0

    def insert_audit_log(
        self,
        *,
        event: str,
        file_hash: str | None = None,
        detected_string: str | None = None,
        action: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        sql = """
            INSERT INTO audit_log (event, file_hash, detected_string, action, details)
            VALUES (%(event)s, %(file_hash)s, %(detected_string)s, %(action)s, %(details)s::jsonb)
            RETURNING audit_id::text AS audit_id, event, file_hash, detected_string, action, details, created_at
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    {
                        "event": event,
                        "file_hash": file_hash,
                        "detected_string": detected_string,
                        "action": action,
                        "details": json.dumps(dict(details or {})),
                    },
                )
                row = dict(cur.fetchone())
                if isinstance(row.get("created_at"), datetime):
                    row["created_at"] = row["created_at"].isoformat()
            conn.commit()
        return row

    def fetch_audit_logs(self, *, event: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses = ["TRUE"]
        params: dict[str, Any] = {"limit": max(1, min(limit, 500))}
        if event:
            clauses.append("event = %(event)s")
            params["event"] = event
        sql = f"""
            SELECT audit_id::text AS audit_id, event, file_hash, detected_string, action, details, created_at
            FROM audit_log
            WHERE {' AND '.join(clauses)}
            ORDER BY created_at DESC
            LIMIT %(limit)s
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = [dict(r) for r in cur.fetchall()]
                for r in rows:
                    if isinstance(r.get("created_at"), datetime):
                        r["created_at"] = r["created_at"].isoformat()
                return rows
