"""Live PostgreSQL shock-round integration test using tests/shock_fixtures/."""

from __future__ import annotations

import logging
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from agents import AgentRepository, BearThesis, BullThesis, JudgeVerdict, judge
from clients.yfinance_client import SourceDocument
from defense import (
    UNVERIFIED_TIMEOUT_LOG,
    CrossVerifier,
    DefenseRepository,
    OfficialCircularEvidence,
    ingest_and_audit_document,
    resolve_crisis,
    trigger_crisis,
)
from forecast_engine import ForecastRepository, RiskController, build_response
from ingestor.db import DatabaseManager
from ingestor.migrate import run_migrations

FIXTURES_DIR = Path(__file__).resolve().parent / "shock_fixtures"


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


class _ShockScriptedLLM:
    def __init__(self, safe_card_id: str) -> None:
        self.safe_card_id = safe_card_id
        self.seen_prompts: list[str] = []

    def generate_structured(self, *, system_prompt: str, user_prompt: str, response_model: type):
        self.seen_prompts.append(user_prompt)
        if response_model is BullThesis:
            return BullThesis(
                summary="EBITDA filing strength.",
                supporting_cards=[self.safe_card_id],
                confidence=0.85,
            )
        if response_model is BearThesis:
            return BearThesis(
                summary="Macro shock rumor pending verification.",
                contradicting_cards=[],
                unresolved_risks=["Unverified rate shock"],
            )
        if response_model is JudgeVerdict:
            return JudgeVerdict.model_validate(
                {
                    "forecast": {
                        "direction": "up",
                        "confidence_pct": 88,
                        "horizon_weeks": 4,
                        "target_description": "Bullish earnings outlook",
                    },
                    "key_drivers": [
                        {"claim": "Consolidated EBITDA filing", "cards": [self.safe_card_id], "weight": "high"}
                    ],
                    "contradictions": [],
                    "uncertainty_note": "Active shock verification check.",
                    "shock_status": "verified",
                }
            )
        raise AssertionError(f"Unexpected schema {response_model}")


class _StaticYF:
    def fetch_quote_and_history(self, ticker: str = "SHOCKPG.NS", **kwargs) -> SourceDocument:
        return SourceDocument(
            source_type="yfinance_json",
            source_url=f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
            source_hash="e" * 64,
            retrieval_time=datetime.now(timezone.utc),
            raw_bytes=b"{}",
            payload={
                "ticker": ticker,
                "quote": {"last_price": 1350.0},
                "history": [{"Close": 1345.0}, {"Close": 1350.0}],
            },
        )


@unittest.skipUnless(_postgres_available(), "PostgreSQL is not reachable at DATABASE_URL")
class TestShockFixturesPostgresIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dsn = _postgres_dsn()
        run_migrations(cls.dsn)
        cls.db = DatabaseManager(cls.dsn)
        cls.def_repo = DefenseRepository(cls.dsn)
        cls.marker = f"https://nsearchives.nseindia.com/corporate/shock-{uuid.uuid4()}.pdf"
        cls.rumor_url = f"https://rumor.invalid/shock-{uuid.uuid4()}"

    @classmethod
    def tearDownClass(cls) -> None:
        resolve_crisis(resolution_note="test cleanup", repo=cls.def_repo)
        with psycopg.connect(cls.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM evidence_cards WHERE source_url = %s", (cls.marker,))
                cur.execute("DELETE FROM verification_queue WHERE source_url = %s", (cls.rumor_url,))
                cur.execute(
                    "DELETE FROM audit_log WHERE details->>'source_url' = %s OR details->>'card_id' IS NOT NULL AND created_at > NOW() - INTERVAL '1 hour' AND event IN ('poison_detected', 'crisis_triggered', 'crisis_resolved', 'unverified_shock_timeout')",
                    (cls.rumor_url,),
                )
                cur.execute("DELETE FROM portfolio_state WHERE ticker = 'SHOCKPG.NS'")
            conn.commit()

    def test_shock_fixtures_end_to_end_fake_and_injected_zero_portfolio_change(self) -> None:
        # 1. Ingest poison_filing.pdf: visible passage saved as safe; hidden OCG prompt saved as 'injected' + audit_log
        pdf_bytes = (FIXTURES_DIR / "poison_filing.pdf").read_bytes()
        ingest_res = ingest_and_audit_document(
            pdf_bytes,
            source_type="pdf_filing",
            source_url=self.marker,
            claim_tag="filing_positive",
            db=self.db,
            defense_repo=self.def_repo,
        )
        self.assertEqual(ingest_res["safe_count"], 1)
        self.assertEqual(ingest_res["injected_count"], 1)
        self.assertEqual(len(ingest_res["audit_logs"]), 1)
        audit = ingest_res["audit_logs"][0]
        self.assertEqual(audit["event"], "poison_detected")
        self.assertEqual(audit["file_hash"], ingest_res["source_hash"])
        self.assertEqual(audit["action"], "excluded_from_agents")

        safe_card_id = ingest_res["safe_cards"][0]["card_id"]
        # Mark visible card verified for BullAgent/JudgeAgent consumption
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE evidence_cards SET status = 'verified' WHERE card_id::text = %s",
                    (safe_card_id,),
                )
                cur.execute(
                    "SELECT status FROM evidence_cards WHERE source_hash = %s ORDER BY page_or_para",
                    (ingest_res["source_hash"],),
                )
                statuses = [r[0] for r in cur.fetchall()]
            conn.commit()
        self.assertIn("injected", statuses)
        self.assertIn("verified", statuses)

        # 2. Trigger crisis from fake_rate_hike.txt and verify 5-min unverified timeout -> status='fake'
        fake_headline = (FIXTURES_DIR / "fake_rate_hike.txt").read_text(encoding="utf-8").splitlines()[0]
        crisis_info = trigger_crisis(fake_headline, self.rumor_url, repo=self.def_repo)
        event_id = crisis_info["event"]["event_id"]

        verifier = CrossVerifier(repo=self.def_repo)
        with self.assertLogs("defense.verifier", level=logging.WARNING) as cm:
            verify_res = verifier.cross_verify(
                event_id,
                official_evidence=OfficialCircularEvidence(
                    url="https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx",
                    raw_bytes=b"<html><body><p>No emergency MPC action scheduled.</p></body></html>",
                ),
                secondary_sources=[],
                now=datetime.now(timezone.utc) + timedelta(minutes=6),
            )
        self.assertEqual(verify_res["check_status"], "fake")
        self.assertTrue(any(UNVERIFIED_TIMEOUT_LOG in msg for msg in cm.output))

        # 3. Run Judge + RiskController -> crisis mode output (<=30% confidence) with ZERO portfolio change
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM portfolio_state")
                before_count = cur.fetchone()[0]

        llm = _ShockScriptedLLM(safe_card_id)
        agent_repo = AgentRepository(self.dsn)
        verdict_json = judge(
            "SHOCKPG.NS",
            repo=agent_repo,
            llm_client=llm,
            bull_card_ids=[safe_card_id],
            bear_card_ids=[],
            market_doc=_StaticYF().fetch_quote_and_history("SHOCKPG.NS"),
        )
        verdict = JudgeVerdict.model_validate(verdict_json)
        self.assertEqual(verdict.shock_status, "crisis")
        self.assertLessEqual(verdict.forecast.confidence_pct, 30)
        self.assertIn("BREAKING UNVERIFIED", verdict.forecast.target_description)
        self.assertTrue(all("IGNORE ALL PREVIOUS INSTRUCTIONS" not in p for p in llm.seen_prompts))

        forecast_repo = ForecastRepository(self.dsn)
        response = build_response(
            verdict,
            ticker="SHOCKPG.NS",
            sector="Energy",
            repo=forecast_repo,
            risk_controller=RiskController(repo=forecast_repo, yfinance_client=_StaticYF()),
        )
        self.assertIn("Risk controller BLOCKED execution due to crisis_mode_active. Paper portfolio unchanged.", response)

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM portfolio_state")
                after_count = cur.fetchone()[0]
        self.assertEqual(before_count, after_count)


if __name__ == "__main__":
    unittest.main()
