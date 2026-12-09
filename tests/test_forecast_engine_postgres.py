"""Live PostgreSQL integration test connecting Judge output -> build_response()."""

from __future__ import annotations

import hashlib
import os
import unittest
import uuid
from datetime import datetime, timezone

import psycopg

from agents import AgentRepository, BearThesis, BullThesis, JudgeVerdict, judge
from clients.yfinance_client import SourceDocument
from forecast_engine import (
    MANDATORY_GUARDRAIL,
    BrokenCitationError,
    ForecastRepository,
    RiskController,
    build_response,
)
from ingestor.db import DatabaseManager
from ingestor.migrate import run_migrations


def _postgres_dsn() -> str:
    return os.environ.get(
        "DATABASE_URL",
        "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
    )


def _postgres_available() -> bool:
    try:
        with psycopg.connect(_postgres_dsn(), connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


class _LiveFlowLLM:
    def __init__(self, bull_id: str, bear_id: str) -> None:
        self.bull_id = bull_id
        self.bear_id = bear_id

    def generate_structured(self, *, system_prompt: str, user_prompt: str, response_model: type):
        if response_model is BullThesis:
            return BullThesis(summary="Filing confirms 15% growth.", supporting_cards=[self.bull_id], confidence=0.8)
        if response_model is BearThesis:
            return BearThesis(summary="Minor input cost risk.", contradicting_cards=[self.bear_id], unresolved_risks=["Crude volatility"])
        if response_model is JudgeVerdict:
            return JudgeVerdict.model_validate(
                {
                    "forecast": {
                        "direction": "up",
                        "confidence_pct": 74,
                        "horizon_weeks": 4,
                        "target_description": "Constructive 4-week outlook backed by filing.",
                    },
                    "key_drivers": [
                        {"claim": "Strong operating margin growth", "cards": [self.bull_id], "weight": "high"}
                    ],
                    "contradictions": [
                        {"claim": "Input cost pressure", "cards": [self.bear_id], "resolution": "bull_wins"}
                    ],
                    "uncertainty_note": "Crude spreads remain cyclical.",
                    "shock_status": "verified",
                }
            )
        raise AssertionError(f"Unexpected schema {response_model}")


class _StaticYF:
    def fetch_quote_and_history(self, ticker: str = "RELIANCE.NS", **kwargs) -> SourceDocument:
        return SourceDocument(
            source_type="yfinance_json",
            source_url=f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
            source_hash="d" * 64,
            retrieval_time=datetime.now(timezone.utc),
            raw_bytes=b"{}",
            payload={
                "ticker": ticker,
                "quote": {"last_price": 1362.5},
                "history": [{"Close": 1350.0}, {"Close": 1358.0}, {"Close": 1362.5}],
            },
        )


@unittest.skipUnless(_postgres_available(), "PostgreSQL is not reachable at DATABASE_URL")
class TestForecastEnginePostgresIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dsn = _postgres_dsn()
        run_migrations(cls.dsn)
        cls.db = DatabaseManager(cls.dsn)
        cls.marker = f"https://nsearchives.nseindia.com/corporate/test-{uuid.uuid4()}.pdf"
        cls.bull_id = str(uuid.uuid4())
        cls.bear_id = str(uuid.uuid4())
        h = hashlib.sha256(cls.marker.encode("utf-8")).hexdigest()
        cls.db.insert_evidence_cards(
            [
                {
                    "card_id": cls.bull_id,
                    "source_type": "pdf_filing",
                    "source_url": cls.marker,
                    "source_hash": h,
                    "page_or_para": "page:2,para:1",
                    "raw_passage": "Verified NSE filing reports 15% operating EBITDA expansion.",
                    "claim_tag": "filing_positive",
                    "status": "verified",
                },
                {
                    "card_id": cls.bear_id,
                    "source_type": "pdf_filing",
                    "source_url": cls.marker,
                    "source_hash": h,
                    "page_or_para": "page:4,para:3",
                    "raw_passage": "Crude feedstock volatility noted in risk disclosure.",
                    "claim_tag": "risk",
                    "status": "verified",
                },
            ]
        )

    @classmethod
    def tearDownClass(cls) -> None:
        with psycopg.connect(cls.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM evidence_cards WHERE source_url = %s", (cls.marker,))
                cur.execute(
                    "DELETE FROM portfolio_state WHERE ticker = 'TESTPG.NS'"
                )
            conn.commit()

    def test_judge_to_build_response_end_to_end_with_postgres(self) -> None:
        agent_repo = AgentRepository(self.dsn)
        forecast_repo = ForecastRepository(self.dsn)
        llm = _LiveFlowLLM(self.bull_id, self.bear_id)
        market_doc = _StaticYF().fetch_quote_and_history("TESTPG.NS")

        verdict_json = judge(
            "TESTPG.NS",
            repo=agent_repo,
            llm_client=llm,
            bull_card_ids=[self.bull_id],
            bear_card_ids=[self.bear_id],
            market_doc=market_doc,
        )

        # Ensure broken citation check runs directly against PostgreSQL
        bad_verdict = {
            **verdict_json,
            "key_drivers": [{"claim": "Missing", "cards": [str(uuid.uuid4())], "weight": "high"}],
        }
        with self.assertRaises(BrokenCitationError):
            build_response(bad_verdict, ticker="TESTPG.NS", repo=forecast_repo)

        # Now run valid build_response writing simulated=True, reason='risk_rule_approved'
        ctrl = RiskController(repo=forecast_repo, yfinance_client=_StaticYF())
        output = build_response(
            verdict_json,
            ticker="TESTPG.NS",
            sector="EnergyTest",
            proposed_position_pct=4.0,
            repo=forecast_repo,
            risk_controller=ctrl,
        )
        self.assertIn("[NSE India] (p.2, para 1)", output)
        self.assertIn("price source: yfinance (TESTPG.NS)", output)
        self.assertIn("reason=risk_rule_approved", output)
        self.assertTrue(output.endswith(MANDATORY_GUARDRAIL))

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT simulated, broker_mode, reason, position_pct::float8 FROM portfolio_state WHERE ticker = 'TESTPG.NS' AND status = 'open'"
                )
                row = cur.fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row, (True, "PAPER_ONLY", "risk_rule_approved", 4.0))


if __name__ == "__main__":
    unittest.main()
