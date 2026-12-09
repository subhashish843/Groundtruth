"""Filtered PostgreSQL data repository for the 4-agent reasoning core."""

from __future__ import annotations

import os
from typing import Any, Sequence

from agents.schemas import EvidenceCardRecord

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore
    dict_row = None  # type: ignore


class AgentRepository:
    """Read-only repository enforcing filtered evidence access and injection exclusion."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or os.environ.get(
            "DATABASE_URL",
            "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
        )

    def _connect(self) -> Any:
        if psycopg is None:
            raise RuntimeError("psycopg is required for PostgreSQL access")
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def fetch_filtered_cards(
        self,
        *,
        claim_tags: Sequence[str] | None = None,
        statuses: Sequence[str] = ("verified",),
        card_ids: Sequence[str] | None = None,
        include_flagged_unverified: bool = False,
        limit: int = 200,
    ) -> list[EvidenceCardRecord]:
        """Fetch evidence cards matching explicit tag/status filters via safe_evidence_cards.

        NEVER returns rows where status = 'injected'.
        """
        if "injected" in statuses:
            raise PermissionError("Agents cannot query status='injected' cards")

        if card_ids is not None and len(card_ids) == 0:
            return []

        clauses = ["status != 'injected'"]
        params: dict[str, Any] = {"limit": max(1, min(limit, 1000))}

        if include_flagged_unverified:
            clauses.append(
                "(status = ANY(%(statuses)s) OR (status = 'unverified' AND coalesce(agent_notes, '') ~* 'flag'))"
            )
        else:
            clauses.append("status = ANY(%(statuses)s)")
        params["statuses"] = list(statuses)

        if claim_tags is not None:
            clauses.append("claim_tag = ANY(%(claim_tags)s)")
            params["claim_tags"] = list(claim_tags)

        if card_ids is not None:
            clauses.append("card_id::text = ANY(%(card_ids)s)")
            params["card_ids"] = [str(cid) for cid in card_ids]

        sql = f"""
            SELECT
                card_id::text, source_type, source_url, source_hash,
                retrieval_time, page_or_para, raw_passage,
                claim_tag, status, agent_notes
            FROM safe_evidence_cards
            WHERE {' AND '.join(clauses)}
            ORDER BY retrieval_time DESC
            LIMIT %(limit)s
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return [EvidenceCardRecord.model_validate(dict(row)) for row in cur.fetchall()]

    def fetch_card_statuses(self, card_ids: Sequence[str]) -> dict[str, str]:
        """Fetch ONLY (card_id, status) metadata to detect if any cited card is 'injected'."""
        clean_ids = [str(cid) for cid in card_ids if cid]
        if not clean_ids:
            return {}
        sql = """
            SELECT card_id::text AS card_id, status
            FROM evidence_cards
            WHERE card_id::text = ANY(%(card_ids)s)
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, {"card_ids": clean_ids})
                return {row["card_id"]: row["status"] for row in cur.fetchall()}

    def fetch_open_portfolio_positions(self) -> list[dict[str, Any]]:
        """Fetch open paper-only positions from portfolio_state."""
        sql = """
            SELECT
                position_id::text, ticker, position_pct::float8 AS position_pct,
                sector, entry_price::float8 AS entry_price, entry_date, status, simulated
            FROM portfolio_state
            WHERE status = 'open' AND simulated = TRUE
            ORDER BY entry_date DESC
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                return [dict(row) for row in cur.fetchall()]

    def fetch_pending_verifications(self, ticker: str | None = None) -> list[dict[str, Any]]:
        """Fetch pending verification_queue items, optionally matched for a ticker."""
        sql = """
            SELECT event_id::text, raw_headline, source_url, check_status, official_source_matched, created_at
            FROM verification_queue
            WHERE check_status = 'pending'
            ORDER BY created_at DESC
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = [dict(row) for row in cur.fetchall()]

        if not ticker:
            return rows

        full_ticker = ticker.strip().upper()
        base_symbol = full_ticker.split(".")[0]
        matched: list[dict[str, Any]] = []
        for row in rows:
            haystack = f"{row.get('raw_headline', '')} {row.get('source_url', '')}".upper()
            if full_ticker in haystack or (base_symbol and base_symbol in haystack):
                matched.append(row)
        return matched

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
