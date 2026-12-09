"""Application-level PostgreSQL repository for main.py and the Demo UI."""

from __future__ import annotations

import json
import math
import os
from datetime import datetime
from typing import Any, Mapping

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore
    dict_row = None  # type: ignore


def _sanitize_json_value(value: Any) -> Any:
    """Replace non-finite floats (NaN, Inf) with None so PostgreSQL JSONB accepts them."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {k: _sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_json_value(item) for item in value]
    return value


def _safe_json_dumps(data: Mapping[str, Any]) -> str:
    """Serialize a mapping to strict RFC 8259 JSON without NaN/Infinity tokens."""
    return json.dumps(_sanitize_json_value(dict(data)), allow_nan=False)


class AppRepository:
    """Unified read/audit repository for FastAPI endpoints and Demo UI panels."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or os.environ.get(
            "DATABASE_URL",
            "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
        )

    def _connect(self) -> Any:
        if psycopg is None:
            raise RuntimeError("psycopg is required for PostgreSQL access")
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def healthcheck(self) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                row = cur.fetchone()
                return bool(row and row["ok"] == 1)

    def count_non_simulated_rows(self) -> int:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) AS cnt FROM portfolio_state WHERE simulated IS DISTINCT FROM TRUE")
                row = cur.fetchone()
                return int(row["cnt"]) if row else 0

    def fetch_latest_db_price(self, ticker: str) -> float | None:
        """Read latest market price for ticker strictly from stored DB evidence_cards."""
        clean_ticker = ticker.strip().upper()
        base_symbol = clean_ticker.split(".")[0]
        sql = """
            SELECT raw_passage, source_url, page_or_para
            FROM safe_evidence_cards
            WHERE status != 'injected'
              AND source_type IN ('yfinance_json', 'nse_json')
              AND (
                  source_url ILIKE %(pattern_full)s
                  OR source_url ILIKE %(pattern_base)s
                  OR raw_passage ILIKE %(pattern_base)s
              )
            ORDER BY retrieval_time DESC, page_or_para DESC
            LIMIT 25
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    {
                        "pattern_full": f"%{clean_ticker}%",
                        "pattern_base": f"%{base_symbol}%",
                    },
                )
                rows = cur.fetchall()

        for row in rows:
            passage = str(row.get("raw_passage") or "").strip()
            if not passage.startswith("{"):
                continue
            try:
                parsed = json.loads(passage)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                if isinstance(parsed.get("quote"), dict) and parsed["quote"].get("last_price"):
                    return float(parsed["quote"]["last_price"])
                if parsed.get("Close"):
                    return float(parsed["Close"])
                if parsed.get("lastPrice"):
                    return float(str(parsed["lastPrice"]).replace(",", ""))
        return None

    def fetch_all_portfolio_rows(self) -> list[dict[str, Any]]:
        """Return all portfolio_state rows with P/L calculated strictly from DB prices."""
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
            ORDER BY entry_date DESC
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = [dict(r) for r in cur.fetchall()]

        db_price_cache: dict[str, float | None] = {}
        for row in rows:
            if isinstance(row.get("entry_date"), datetime):
                row["entry_date"] = row["entry_date"].isoformat()
            tkr = str(row["ticker"])
            if tkr not in db_price_cache:
                db_price_cache[tkr] = self.fetch_latest_db_price(tkr)
            db_price = db_price_cache[tkr]
            entry_price = float(row["entry_price"])
            if db_price is not None and entry_price > 0:
                row["current_db_price"] = round(db_price, 4)
                row["pnl_pct"] = round(((db_price - entry_price) / entry_price) * 100.0, 2)
                row["price_source"] = "evidence_cards_db"
            else:
                row["current_db_price"] = round(entry_price, 4)
                row["pnl_pct"] = 0.0
                row["price_source"] = "entry_price_db_fallback"
        return rows

    def fetch_recent_evidence_cards(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return recent non-injected evidence cards (WHERE status != 'injected')."""
        sql = """
            SELECT
                card_id::text AS card_id,
                source_type,
                source_url,
                source_hash,
                retrieval_time,
                page_or_para,
                raw_passage,
                claim_tag,
                status,
                agent_notes
            FROM evidence_cards
            WHERE status != 'injected'
            ORDER BY retrieval_time DESC
            LIMIT %(limit)s
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, {"limit": max(1, min(limit, 200))})
                rows = [dict(r) for r in cur.fetchall()]
                for r in rows:
                    if isinstance(r.get("retrieval_time"), datetime):
                        r["retrieval_time"] = r["retrieval_time"].isoformat()
                return rows

    def count_quarantined_cards(self) -> int:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) AS cnt FROM evidence_cards WHERE status = 'injected'")
                row = cur.fetchone()
                return int(row["cnt"]) if row else 0

    def save_research_run(
        self,
        *,
        ticker: str,
        query: str,
        bull_thesis: Mapping[str, Any],
        bear_thesis: Mapping[str, Any],
        risk_state: Mapping[str, Any],
        judge_json: Mapping[str, Any],
        citations_text: str,
        risk_decision: Mapping[str, Any],
        formatted_response: str,
    ) -> dict[str, Any]:
        sql = """
            INSERT INTO research_runs (
                ticker, query, bull_thesis_json, bear_thesis_json,
                risk_state_json, judge_json, citations_text,
                risk_decision_json, formatted_response
            )
            VALUES (
                %(ticker)s, %(query)s, %(bull)s::jsonb, %(bear)s::jsonb,
                %(risk_state)s::jsonb, %(judge)s::jsonb, %(citations)s,
                %(risk_decision)s::jsonb, %(formatted)s
            )
            RETURNING run_id::text AS run_id, ticker, query, created_at
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    {
                        "ticker": ticker,
                        "query": query,
                        "bull": _safe_json_dumps(bull_thesis),
                        "bear": _safe_json_dumps(bear_thesis),
                        "risk_state": _safe_json_dumps(risk_state),
                        "judge": _safe_json_dumps(judge_json),
                        "citations": citations_text,
                        "risk_decision": _safe_json_dumps(risk_decision),
                        "formatted": formatted_response,
                    },
                )
                row = dict(cur.fetchone())
                if isinstance(row.get("created_at"), datetime):
                    row["created_at"] = row["created_at"].isoformat()
            conn.commit()
        return row

    def fetch_latest_research_run(self, ticker: str | None = None) -> dict[str, Any] | None:
        if ticker:
            sql = """
                SELECT
                    run_id::text AS run_id, ticker, query,
                    bull_thesis_json, bear_thesis_json, risk_state_json,
                    judge_json, citations_text, risk_decision_json,
                    formatted_response, created_at
                FROM research_runs
                WHERE upper(ticker) = upper(%(ticker)s)
                ORDER BY created_at DESC
                LIMIT 1
            """
            params: dict[str, Any] = {"ticker": ticker}
        else:
            sql = """
                SELECT
                    run_id::text AS run_id, ticker, query,
                    bull_thesis_json, bear_thesis_json, risk_state_json,
                    judge_json, citations_text, risk_decision_json,
                    formatted_response, created_at
                FROM research_runs
                ORDER BY created_at DESC
                LIMIT 1
            """
            params = {}
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                row = cur.fetchone()
                if row is None:
                    return None
                res = dict(row)
                if isinstance(res.get("created_at"), datetime):
                    res["created_at"] = res["created_at"].isoformat()
                return res

    def fetch_verification_queue(self, limit: int = 25) -> list[dict[str, Any]]:
        sql = """
            SELECT
                event_id::text AS event_id, raw_headline, source_url,
                check_status, official_source_matched, source_hash,
                secondary_sources, resolution_notes, created_at, updated_at
            FROM verification_queue
            ORDER BY created_at DESC
            LIMIT %(limit)s
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, {"limit": max(1, min(limit, 200))})
                rows = [dict(r) for r in cur.fetchall()]
                for r in rows:
                    for col in ("created_at", "updated_at"):
                        if isinstance(r.get(col), datetime):
                            r[col] = r[col].isoformat()
                return rows
