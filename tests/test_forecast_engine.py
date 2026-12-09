"""Unit tests for citation renderer, deterministic RiskController rules, and forecast formatter."""

from __future__ import annotations

import copy
import unittest
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from clients.yfinance_client import SourceDocument
from forecast_engine import (
    MANDATORY_GUARDRAIL,
    BrokenCitationError,
    RiskController,
    build_response,
    render_citations,
)


class FakeForecastRepo:
    """In-memory repository mirroring evidence_cards and portfolio_state behavior."""

    def __init__(
        self,
        cards: dict[str, dict[str, Any]] | None = None,
        positions: list[dict[str, Any]] | None = None,
    ) -> None:
        self.cards = cards or {}
        self.positions = positions or []
        self.writes_log: list[dict[str, Any]] = []

    def fetch_evidence_cards_by_ids(self, card_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        return {cid: self.cards[cid] for cid in card_ids if cid in self.cards}

    def fetch_open_portfolio_positions(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(p) for p in self.positions if p.get("status") == "open" and p.get("simulated") is True]

    def apply_portfolio_writes(
        self,
        *,
        close_position_ids: Sequence[str] = (),
        new_positions: Sequence[Mapping[str, Any]] = (),
        reason: str,
        headers: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        for pos in self.positions:
            if pos["position_id"] in close_position_ids:
                pos["status"] = "closed"
                pos["reason"] = reason

        written: list[dict[str, Any]] = []
        for item in new_positions:
            assert item.get("simulated") is True
            row = {
                "position_id": str(uuid.uuid4()),
                "ticker": item["ticker"],
                "position_pct": float(item["position_pct"]),
                "sector": item["sector"],
                "entry_price": float(item["entry_price"]),
                "entry_date": datetime.now(timezone.utc).isoformat(),
                "status": item.get("status", "open"),
                "simulated": True,
                "broker_mode": "PAPER_ONLY",
                "reason": item.get("reason") or reason,
                "audit_metadata": item.get("audit_metadata") or {},
            }
            self.positions.append(row)
            written.append(copy.deepcopy(row))
        self.writes_log.append({"close_ids": list(close_position_ids), "inserted": written, "reason": reason})
        return written


class _FakeYFinanceClient:
    def __init__(self, price: float = 1350.0, closes: list[float] | None = None) -> None:
        self.price = price
        self.closes = closes or [round(price * 0.99, 2), price, price]

    def fetch_quote_and_history(self, ticker: str = "RELIANCE.NS", **kwargs: Any) -> SourceDocument:
        return SourceDocument(
            source_type="yfinance_json",
            source_url=f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
            source_hash="a" * 64,
            retrieval_time=datetime.now(timezone.utc),
            raw_bytes=b"{}",
            payload={
                "ticker": ticker,
                "quote": {"last_price": self.price},
                "history": [{"Close": c} for c in self.closes],
            },
        )


def _judge_json(
    *,
    direction: str = "up",
    confidence_pct: int = 75,
    shock_status: str = "verified",
    driver_cards: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "forecast": {
            "direction": direction,
            "confidence_pct": confidence_pct,
            "horizon_weeks": 4,
            "target_description": "Moderate upside on O2C margins",
        },
        "key_drivers": [
            {
                "claim": "EBITDA expansion in Q2",
                "cards": driver_cards if driver_cards is not None else ["card-1"],
                "weight": "high",
            }
        ],
        "contradictions": [],
        "uncertainty_note": "Global refining spreads remain cyclical.",
        "shock_status": shock_status,
    }


def _sample_card(card_id: str = "card-1", status: str = "verified", long_text: bool = False) -> dict[str, Any]:
    passage = ("A" * 240) if long_text else "Consolidated EBITDA grew 14% YoY on strong O2C spreads."
    return {
        "card_id": card_id,
        "source_type": "pdf_filing",
        "source_url": "https://nsearchives.nseindia.com/corporate/RELIANCE_Q2.pdf",
        "retrieval_time": "2026-12-09T14:54:16+00:00",
        "page_or_para": "page:3,para:2",
        "raw_passage": passage,
        "status": status,
    }


class TestForecastEngine(unittest.TestCase):
    def test_render_citations_exact_format_and_html_mode(self) -> None:
        repo = FakeForecastRepo(cards={"card-1": _sample_card("card-1", long_text=True)})
        md = render_citations(_judge_json(), repo=repo, output_format="markdown")
        expected_prefix = (
            "[NSE India] (p.3, para 2), retrieved 2026-12-09T14:54:16+00:00: "
            f"'{('A' * 200)}...'"
        )
        self.assertIn(expected_prefix, md)
        self.assertTrue(md.startswith("[^1]: "))

        html_out = render_citations(_judge_json(), repo=repo, output_format="html")
        self.assertIn("<ol class=\"citations\"><li id=\"cite-1\">", html_out)
        self.assertIn(expected_prefix, html_out)

    def test_broken_citation_blocks_output_and_prevents_portfolio_write(self) -> None:
        repo = FakeForecastRepo(cards={})
        with self.assertRaises(BrokenCitationError) as ctx:
            build_response(
                _judge_json(driver_cards=["missing-uuid-99"]),
                repo=repo,
                risk_controller=RiskController(repo=repo, yfinance_client=_FakeYFinanceClient()),
            )
        self.assertEqual(str(ctx.exception), "Broken citation: missing-uuid-99 missing.")
        self.assertEqual(repo.writes_log, [])

    def test_injected_citation_is_also_blocked(self) -> None:
        repo = FakeForecastRepo(cards={"inj-1": _sample_card("inj-1", status="injected")})
        with self.assertRaises(BrokenCitationError) as ctx:
            render_citations(_judge_json(driver_cards=["inj-1"]), repo=repo)
        self.assertEqual(str(ctx.exception), "Broken citation: inj-1 missing.")

    def test_risk_rule_a_max_single_position_10_pct(self) -> None:
        repo = FakeForecastRepo(
            cards={"card-1": _sample_card()},
            positions=[
                {
                    "position_id": "pos-1",
                    "ticker": "RELIANCE.NS",
                    "position_pct": 8.0,
                    "sector": "Energy",
                    "entry_price": 1340.0,
                    "status": "open",
                    "simulated": True,
                }
            ],
        )
        ctrl = RiskController(repo=repo, yfinance_client=_FakeYFinanceClient(1350.0))
        out = build_response(
            _judge_json(direction="up", confidence_pct=78),
            ticker="RELIANCE.NS",
            sector="Energy",
            proposed_position_pct=5.0,  # 8 + 5 = 13 > 10
            repo=repo,
            risk_controller=ctrl,
        )
        self.assertIn(
            "Forecast: up (78%). Risk controller BLOCKED execution due to risk_rule_a. Paper portfolio unchanged.",
            out,
        )
        self.assertEqual(repo.writes_log, [])
        self.assertTrue(out.endswith(MANDATORY_GUARDRAIL))

    def test_risk_rule_b_max_sector_exposure_20_pct(self) -> None:
        repo = FakeForecastRepo(
            cards={"card-1": _sample_card()},
            positions=[
                {
                    "position_id": "pos-1",
                    "ticker": "RELIANCE.NS",
                    "position_pct": 10.0,
                    "sector": "Energy",
                    "entry_price": 1340.0,
                    "status": "open",
                    "simulated": True,
                },
                {
                    "position_id": "pos-2",
                    "ticker": "ONGC.NS",
                    "position_pct": 6.0,
                    "sector": "Energy",
                    "entry_price": 260.0,
                    "status": "open",
                    "simulated": True,
                },
            ],
        )
        ctrl = RiskController(repo=repo, yfinance_client=_FakeYFinanceClient(150.0))
        out = build_response(
            _judge_json(direction="up", confidence_pct=80),
            ticker="BPCL.NS",
            sector="Energy",
            proposed_position_pct=5.0,  # 16 + 5 = 21 > 20
            repo=repo,
            risk_controller=ctrl,
        )
        self.assertIn("BLOCKED execution due to risk_rule_b. Paper portfolio unchanged.", out)
        self.assertEqual(repo.writes_log, [])

    def test_risk_rule_c_drawdown_over_15_reduces_all_positions_by_30_pct(self) -> None:
        repo = FakeForecastRepo(
            cards={"card-1": _sample_card()},
            positions=[
                {
                    "position_id": "pos-1",
                    "ticker": "RELIANCE.NS",
                    "position_pct": 10.0,
                    "sector": "Energy",
                    "entry_price": 1500.0,
                    "status": "open",
                    "simulated": True,
                },
                {
                    "position_id": "pos-2",
                    "ticker": "TCS.NS",
                    "position_pct": 10.0,
                    "sector": "IT",
                    "entry_price": 4000.0,
                    "status": "open",
                    "simulated": True,
                },
            ],
        )
        ctrl = RiskController(repo=repo, yfinance_client=_FakeYFinanceClient(1200.0, closes=[1500.0, 1200.0]))
        out = build_response(
            _judge_json(direction="up", confidence_pct=75),
            ticker="RELIANCE.NS",
            sector="Energy",
            drawdown_pct=20.0,
            repo=repo,
            risk_controller=ctrl,
        )
        self.assertIn("REDUCED", out)
        self.assertIn("price source: yfinance (RELIANCE.NS)", out)
        self.assertIn("reason=risk_rule_c", out)
        open_after = repo.fetch_open_portfolio_positions()
        self.assertEqual(len(open_after), 2)
        self.assertEqual([p["position_pct"] for p in open_after], [7.0, 7.0])
        self.assertTrue(all(p["simulated"] is True and p["reason"] == "risk_rule_c" for p in open_after))

    def test_risk_rule_d_low_confidence_blocks_new_and_reduces_existing(self) -> None:
        # No open position -> BLOCKED
        repo_empty = FakeForecastRepo(cards={"card-1": _sample_card()}, positions=[])
        ctrl_empty = RiskController(repo=repo_empty, yfinance_client=_FakeYFinanceClient(1350.0))
        out_blocked = build_response(
            _judge_json(direction="up", confidence_pct=45, shock_status="verified"),
            repo=repo_empty,
            risk_controller=ctrl_empty,
        )
        self.assertIn("BLOCKED execution due to risk_rule_d. Paper portfolio unchanged.", out_blocked)

        # Open position -> REDUCED
        repo_open = FakeForecastRepo(
            cards={"card-1": _sample_card()},
            positions=[
                {
                    "position_id": "pos-1",
                    "ticker": "RELIANCE.NS",
                    "position_pct": 8.0,
                    "sector": "Energy",
                    "entry_price": 1340.0,
                    "status": "open",
                    "simulated": True,
                }
            ],
        )
        ctrl_open = RiskController(repo=repo_open, yfinance_client=_FakeYFinanceClient(1350.0))
        out_reduced = build_response(
            _judge_json(direction="up", confidence_pct=45, shock_status="verified"),
            repo=repo_open,
            risk_controller=ctrl_open,
        )
        self.assertIn("reason=risk_rule_d", out_reduced)
        open_after = repo_open.fetch_open_portfolio_positions()
        self.assertEqual(open_after[0]["position_pct"], 4.0)
        self.assertEqual(open_after[0]["reason"], "risk_rule_d")

    def test_risk_rule_e_shock_reduces_existing_by_50_pct(self) -> None:
        repo = FakeForecastRepo(
            cards={"card-1": _sample_card()},
            positions=[
                {
                    "position_id": "pos-1",
                    "ticker": "RELIANCE.NS",
                    "position_pct": 8.0,
                    "sector": "Energy",
                    "entry_price": 1340.0,
                    "status": "open",
                    "simulated": True,
                }
            ],
        )
        ctrl = RiskController(repo=repo, yfinance_client=_FakeYFinanceClient(1350.0))
        out = build_response(
            _judge_json(direction="up", confidence_pct=40, shock_status="unverified"),
            repo=repo,
            risk_controller=ctrl,
        )
        self.assertIn("reason=risk_rule_e", out)
        open_after = repo.fetch_open_portfolio_positions()
        self.assertEqual(open_after[0]["position_pct"], 4.0)
        self.assertTrue(open_after[0]["simulated"])

    def test_clean_up_forecast_executes_simulated_entry_with_guardrail(self) -> None:
        repo = FakeForecastRepo(cards={"card-1": _sample_card()}, positions=[])
        ctrl = RiskController(repo=repo, yfinance_client=_FakeYFinanceClient(1355.5))
        out = build_response(
            _judge_json(direction="up", confidence_pct=76, shock_status="verified"),
            ticker="RELIANCE.NS",
            sector="Energy",
            proposed_position_pct=6.0,
            repo=repo,
            risk_controller=ctrl,
        )
        self.assertIn("Forecast: up (76%). Risk controller EXECUTED: simulated trade entry for RELIANCE.NS", out)
        self.assertIn("price source: yfinance (RELIANCE.NS)", out)
        self.assertIn("[NSE India] (p.3, para 2)", out)
        self.assertTrue(out.endswith(MANDATORY_GUARDRAIL))
        open_after = repo.fetch_open_portfolio_positions()
        self.assertEqual(len(open_after), 1)
        self.assertEqual(open_after[0]["position_pct"], 6.0)
        self.assertTrue(open_after[0]["simulated"])
        self.assertEqual(open_after[0]["reason"], "risk_rule_approved")


if __name__ == "__main__":
    unittest.main()
