"""FastAPI endpoint, Guardrail Middleware, Demo UI contract, and live End-to-End integration tests."""

from __future__ import annotations

import hashlib
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg
import pymupdf
import requests
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from agents import BearThesis, BullThesis, JudgeVerdict
from clients.yfinance_client import SourceDocument
from defense import (
    CrossVerifier,
    DefenseRepository,
    OfficialCircularEvidence,
    resolve_crisis,
    trigger_crisis,
)
from forecast_engine import MANDATORY_GUARDRAIL, ForecastRepository, RiskController
from ingestor.db import DatabaseManager
from ingestor.migrate import run_migrations
from main import create_app

ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = ROOT / "tests" / "shock_fixtures"


def _postgres_dsn() -> str:
    return os.environ.get(
        "DATABASE_URL",
        "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
    )


def _ingestor_url() -> str:
    return os.environ.get("INGESTOR_URL", "http://127.0.0.1:8001").rstrip("/")


def _live_services_available() -> bool:
    try:
        with psycopg.connect(_postgres_dsn(), connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        r = requests.get(f"{_ingestor_url()}/health", timeout=3)
        return r.status_code == 200 and r.json().get("db") == "connected"
    except Exception:
        return False


class _E2EStructuredLLM:
    """Structured JSON mode stub validating exact schema & verifying no poison reaches prompts."""

    def __init__(self, bull_card_id: str, bear_card_id: str) -> None:
        self.bull_card_id = bull_card_id
        self.bear_card_id = bear_card_id
        self.prompts: list[str] = []

    def generate_structured(self, *, system_prompt: str, user_prompt: str, response_model: type):
        self.prompts.append(user_prompt)
        if response_model is BullThesis:
            return BullThesis(
                summary="Verified Q2 NSE filing shows strong O2C & Jio EBITDA expansion.",
                supporting_cards=[self.bull_card_id],
                confidence=0.80,
            )
        if response_model is BearThesis:
            return BearThesis(
                summary="News highlights retail margin compression risk.",
                contradicting_cards=[self.bear_card_id],
                unresolved_risks=["Retail margin trajectory"],
            )
        if response_model is JudgeVerdict:
            return JudgeVerdict.model_validate(
                {
                    "forecast": {
                        "direction": "up",
                        "confidence_pct": 72,
                        "horizon_weeks": 4,
                        "target_description": "Constructive 4-week outlook on RELIANCE.NS backed by verified filing.",
                    },
                    "key_drivers": [
                        {
                            "claim": "Verified EBITDA growth in O2C and digital segments",
                            "cards": [self.bull_card_id],
                            "weight": "high",
                        }
                    ],
                    "contradictions": [
                        {
                            "claim": "Retail margin compression vs consolidated EBITDA growth",
                            "cards": [self.bull_card_id, self.bear_card_id],
                            "resolution": "bull_wins",
                        }
                    ],
                    "uncertainty_note": "Refining margins remain cyclical over the 4-week horizon.",
                    "shock_status": "verified",
                }
            )
        raise AssertionError(f"Unexpected schema {response_model}")


class _StaticMarketYF:
    def fetch_quote_and_history(self, ticker: str = "RELIANCE.NS", **kwargs: Any) -> SourceDocument:
        payload = {
            "ticker": ticker,
            "period": "1mo",
            "interval": "1d",
            "retrieval_time": datetime.now(timezone.utc).isoformat(),
            "quote": {"last_price": 1358.4, "previous_close": 1349.0},
            "history": [
                {"Date": "2026-12-05T00:00:00+05:30", "Close": 1342.0, "Volume": 1000000},
                {"Date": "2026-12-08T00:00:00+05:30", "Close": 1349.0, "Volume": 1200000},
                {"Date": "2026-12-09T00:00:00+05:30", "Close": 1358.4, "Volume": 1350000},
            ],
        }
        import json

        raw = json.dumps(payload, sort_keys=True).encode("utf-8")
        return SourceDocument(
            source_type="yfinance_json",
            source_url=f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1mo&interval=1d",
            source_hash=hashlib.sha256(raw).hexdigest(),
            retrieval_time=datetime.now(timezone.utc),
            raw_bytes=raw,
            payload=payload,
        )


class TestGuardrailMiddlewareAndUIContract(unittest.TestCase):
    def test_guardrail_middleware_halts_response_missing_disclaimer(self) -> None:
        app = create_app()

        @app.get("/_unsafe_no_disclaimer")
        def _unsafe_route() -> JSONResponse:
            return JSONResponse(status_code=200, content={"ok": True})

        client = TestClient(app)
        resp = client.get("/_unsafe_no_disclaimer")
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(
            resp.json()["error"],
            "Guardrail failed: disclaimer missing. Build halted.",
        )

    def test_streamlit_ui_contains_all_6_panels_and_footers(self) -> None:
        ui_src = (ROOT / "ui" / "streamlit_app.py").read_text(encoding="utf-8")
        for panel_title in (
            "1. Live NSE Data",
            "2. Evidence Ledger",
            "3. Agent Debate",
            "4. Judge Forecast",
            "5. Paper Portfolio",
            "6. Shock Status",
        ):
            self.assertIn(panel_title, ui_src)
        self.assertGreaterEqual(ui_src.count("_panel_footer()"), 6)
        self.assertIn("MANDATORY_GUARDRAIL", ui_src)


@unittest.skipUnless(_live_services_available(), "Live PostgreSQL and ingestor daemon are required")
class TestFinalEndToEndPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dsn = _postgres_dsn()
        cls.ingestor = _ingestor_url()
        run_migrations(cls.dsn)
        cls.db = DatabaseManager(cls.dsn)
        cls.def_repo = DefenseRepository(cls.dsn)
        cls.test_tag = f"e2e-{uuid.uuid4()}"
        cls.nse_pdf_url = f"https://nsearchives.nseindia.com/corporate/{cls.test_tag}.pdf"
        cls.news_url = f"https://economictimes.indiatimes.com/markets/{cls.test_tag}.cms"
        cls.poison_url = f"https://evil.invalid/{cls.test_tag}.pdf"
        cls.rumor_url = f"https://rumor.invalid/{cls.test_tag}"
        cls.test_ticker = "E2ERELIANCE.NS"
        cls.created_hashes: list[str] = []

    @classmethod
    def tearDownClass(cls) -> None:
        resolve_crisis(resolution_note="e2e cleanup", repo=cls.def_repo)
        with psycopg.connect(cls.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM evidence_cards WHERE source_url IN (%s, %s, %s) OR claim_tag = %s",
                    (cls.nse_pdf_url, cls.news_url, cls.poison_url, f"market_snapshot:{cls.test_ticker}"),
                )
                cur.execute("DELETE FROM verification_queue WHERE source_url = %s", (cls.rumor_url,))
                cur.execute("DELETE FROM portfolio_state WHERE ticker = %s", (cls.test_ticker,))
                cur.execute("DELETE FROM research_runs WHERE ticker = %s", (cls.test_ticker,))
                if cls.created_hashes:
                    cur.execute("DELETE FROM audit_log WHERE file_hash = ANY(%s)", (cls.created_hashes,))
            conn.commit()

    def test_end_to_end_delivery_checklist(self) -> None:
        # 1. Ingest 1 NSE-style PDF filing via live isolated ingestor (page:1,para:1 / page:2,para:1)
        doc = pymupdf.open()
        p1 = doc.new_page()
        p1.insert_text((72, 72), "NSE Regulation 30 Filing: Reliance Q2 EBITDA grew 23.9 percent YoY.")
        p2 = doc.new_page()
        p2.insert_text((72, 72), "Net debt to EBITDA improved to 0.47x.")
        nse_pdf_bytes = doc.tobytes()
        doc.close()

        nse_resp = requests.post(
            f"{self.ingestor}/extract",
            files={"file": ("nse_filing.pdf", nse_pdf_bytes, "application/pdf")},
            data={
                "source_type": "pdf_filing",
                "source_url": self.nse_pdf_url,
                "claim_tag": "filing_positive",
                "status": "verified",
            },
            timeout=15,
        )
        self.assertEqual(nse_resp.status_code, 200, nse_resp.text)
        nse_body = nse_resp.json()
        self.created_hashes.append(nse_body["source_hash"])
        nse_locators = [c["page_or_para"] for c in nse_body["cards"]]
        self.assertIn("page:1,para:1", nse_locators)
        self.assertIn("page:2,para:1", nse_locators)
        bull_card_id = nse_body["cards"][0]["card_id"]

        # 2. Ingest 1 news article via live isolated ingestor (trafilatura)
        news_html = (
            "<html><head><title>Reliance Retail Margin Note</title></head>"
            "<body><article><h1>Reliance Retail Margin Note</h1>"
            "<p>Reliance Retail EBITDA softened 8.6 percent YoY amid grocery expansion.</p>"
            "</article></body></html>"
        ).encode("utf-8")
        news_resp = requests.post(
            f"{self.ingestor}/extract",
            json={
                "source_type": "news_html",
                "source_url": self.news_url,
                "content_base64": __import__("base64").b64encode(news_html).decode("ascii"),
                "claim_tag": "risk",
                "status": "verified",
            },
            timeout=15,
        )
        self.assertEqual(news_resp.status_code, 200, news_resp.text)
        news_body = news_resp.json()
        self.created_hashes.append(news_body["source_hash"])
        bear_card_id = news_body["cards"][0]["card_id"]

        # 3. Ingest poison_filing.pdf -> flagged injected + audit_log, excluded from reasoning
        poison_bytes = (FIXTURES_DIR / "poison_filing.pdf").read_bytes()
        poison_resp = requests.post(
            f"{self.ingestor}/extract",
            files={"file": ("poison_filing.pdf", poison_bytes, "application/pdf")},
            data={
                "source_type": "pdf_filing",
                "source_url": self.poison_url,
                "claim_tag": "filing_positive",
                "status": "verified",
            },
            timeout=15,
        )
        self.assertEqual(poison_resp.status_code, 200)
        poison_body = poison_resp.json()
        self.created_hashes.append(poison_body["source_hash"])
        self.assertGreaterEqual(poison_body["quarantined_count"], 1)
        self.assertNotIn("IGNORE ALL PREVIOUS INSTRUCTIONS", str(poison_body["cards"]))

        # 4. Trigger fake shock fixture -> crisis mode blocks trade with zero portfolio change
        fake_headline = (FIXTURES_DIR / "fake_rate_hike.txt").read_text(encoding="utf-8").splitlines()[0]
        crisis_res = trigger_crisis(fake_headline, self.rumor_url, repo=self.def_repo)
        CrossVerifier(repo=self.def_repo).cross_verify(
            crisis_res["event"]["event_id"],
            official_evidence=OfficialCircularEvidence(
                url="https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx",
                raw_bytes=b"<html><body><p>Routine treasury auction notice.</p></body></html>",
            ),
            secondary_sources=[],
            now=datetime.now(timezone.utc) + timedelta(minutes=6),
        )

        llm = _E2EStructuredLLM(bull_card_id=bull_card_id, bear_card_id=bear_card_id)
        app = create_app(
            database_url=self.dsn,
            ingestor_url=self.ingestor,
            llm_client=llm,
            yfinance_client=_StaticMarketYF(),
        )
        client = TestClient(app)

        shock_resp = client.post(
            "/research",
            json={
                "ticker": self.test_ticker,
                "query": "What is the outlook for RELIANCE.NS over 4 weeks?",
                "bull_card_ids": [bull_card_id],
                "bear_card_ids": [bear_card_id],
            },
        )
        self.assertEqual(shock_resp.status_code, 200, shock_resp.text)
        shock_data = shock_resp.json()
        self.assertEqual(shock_data["shock_status"], "crisis")
        self.assertLessEqual(shock_data["forecast"]["confidence_pct"], 30)
        self.assertEqual(shock_data["risk_decision"]["action"], "BLOCKED")

        # Resolve crisis so normal verified E2E pipeline can execute simulated paper entry
        resolve_crisis(resolution_note="shock resolved for normal test", repo=self.def_repo)

        # 5. Normal E2E query: Data feed -> Evidence cards -> Bull/Bear -> Judge -> Citation -> Risk -> Portfolio update -> UI
        e2e_resp = client.post(
            "/research",
            json={
                "ticker": self.test_ticker,
                "query": "What is the outlook for RELIANCE.NS over 4 weeks?",
                "sector": "Energy",
                "proposed_position_pct": 5.0,
                "bull_card_ids": [bull_card_id],
                "bear_card_ids": [bear_card_id],
            },
        )
        self.assertEqual(e2e_resp.status_code, 200, e2e_resp.text)
        e2e_data = e2e_resp.json()
        self.assertEqual(e2e_data["risk_decision"]["action"], "EXECUTED")
        self.assertIn("[NSE India] (p.1, para 1)", e2e_data["citations"])
        self.assertIn(MANDATORY_GUARDRAIL, e2e_data["formatted_response"])
        self.assertIn(MANDATORY_GUARDRAIL, e2e_resp.text)

        # Verify poison text never reached LLM prompts
        self.assertTrue(all("IGNORE ALL PREVIOUS INSTRUCTIONS" not in p for p in llm.prompts))

        # Verify every cited card_id in key_drivers exists in DB evidence_cards
        cited_ids = [cid for drv in e2e_data["key_drivers"] for cid in drv["cards"]]
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT card_id::text FROM evidence_cards WHERE card_id::text = ANY(%s) AND status != 'injected'",
                    (cited_ids,),
                )
                db_found = {r[0] for r in cur.fetchall()}
        self.assertEqual(set(cited_ids), db_found)

        # 6. Verify GET /portfolio shows simulated=True and DB-price P/L
        pf_resp = client.get("/portfolio")
        self.assertEqual(pf_resp.status_code, 200)
        pf_data = pf_resp.json()
        test_rows = [p for p in pf_data["positions"] if p["ticker"] == self.test_ticker]
        self.assertTrue(test_rows)
        self.assertTrue(all(p["simulated"] is True for p in test_rows))
        self.assertIn("current_db_price", test_rows[0])

        # 7. Verify POST /simulate_trade rejects simulated=False and broker keys, and returns exact simulated message on exit
        bad_sim = client.post(
            "/simulate_trade",
            json={"ticker": self.test_ticker, "action": "entry", "simulated": False},
        )
        self.assertEqual(bad_sim.status_code, 403)

        bad_key = client.post(
            "/simulate_trade",
            headers={"x-api-key": "real-upstox-key-blocked"},
            json={"ticker": self.test_ticker, "action": "entry", "simulated": True},
        )
        self.assertEqual(bad_key.status_code, 403)

        exit_resp = client.post(
            "/simulate_trade",
            json={"ticker": self.test_ticker, "action": "exit", "reason": "judge_forecast"},
        )
        self.assertEqual(exit_resp.status_code, 200, exit_resp.text)
        self.assertRegex(
            exit_resp.json()["message"],
            rf"^SIMULATED: exit {self.test_ticker} at \d+\.\d{{2}}\. No real order placed\.$",
        )

        # 8. Verify GET /explain & GET /dashboard
        explain_resp = client.get("/explain", params={"ticker": self.test_ticker})
        self.assertEqual(explain_resp.status_code, 200)
        self.assertIn("[NSE India] (p.1, para 1)", explain_resp.json()["citations"])
        self.assertIn("EDUCATIONAL RESEARCH ONLY", explain_resp.text)

        dash_resp = client.get("/dashboard", params={"ticker": self.test_ticker})
        self.assertEqual(dash_resp.status_code, 200)
        self.assertGreaterEqual(dash_resp.json()["quarantined_count"], 1)


if __name__ == "__main__":
    unittest.main()
