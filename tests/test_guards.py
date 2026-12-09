"""Tests for hard paper-only constraints, broker key rejection, Upstox read-only guard, and no-LLM isolation."""

from __future__ import annotations

import sys
import types
import unittest

from clients.upstox_readonly import UpstoxReadOnlyClient
from ingestor.config import IsolationViolationError, enforce_no_llm_isolation
from ingestor.guards import (
    BrokerKeyViolation,
    PaperOnlyViolation,
    assert_paper_only_portfolio_write,
    assert_upstox_read_only,
)


class TestHardConstraints(unittest.TestCase):
    def test_portfolio_write_requires_simulated_true(self) -> None:
        ok = assert_paper_only_portfolio_write(
            {
                "ticker": "RELIANCE.NS",
                "position_pct": 10.0,
                "sector": "Energy",
                "entry_price": 2900.0,
                "status": "open",
                "simulated": True,
            },
            check_env=False,
        )
        self.assertTrue(ok["simulated"])
        self.assertEqual(ok["broker_mode"], "PAPER_ONLY")

        with self.assertRaises(PaperOnlyViolation):
            assert_paper_only_portfolio_write(
                {
                    "ticker": "RELIANCE.NS",
                    "position_pct": 10.0,
                    "sector": "Energy",
                    "entry_price": 2900.0,
                    "simulated": False,
                },
                check_env=False,
            )

        with self.assertRaises(PaperOnlyViolation):
            assert_paper_only_portfolio_write(
                {"ticker": "RELIANCE.NS", "position_pct": 10.0, "sector": "Energy", "entry_price": 2900.0},
                check_env=False,
            )

    def test_rejects_real_broker_api_keys_in_payload_headers_and_env(self) -> None:
        base_record = {
            "ticker": "TCS.NS",
            "position_pct": 5.0,
            "sector": "IT",
            "entry_price": 4100.0,
            "simulated": True,
        }

        with self.assertRaises(BrokerKeyViolation):
            assert_paper_only_portfolio_write(
                {**base_record, "audit_metadata": {"upstox_api_key": "real-key-123456"}},
                check_env=False,
            )

        with self.assertRaises(BrokerKeyViolation):
            assert_paper_only_portfolio_write(
                base_record,
                headers={"Authorization": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"},
                check_env=False,
            )

        with self.assertRaises(BrokerKeyViolation):
            assert_paper_only_portfolio_write(
                base_record,
                env={"UPSTOX_ACCESS_TOKEN": "live-oauth-token"},
                check_env=True,
            )

    def test_upstox_strictly_read_only(self) -> None:
        self.assertEqual(
            assert_upstox_read_only("GET", "/v2/market-quote/quotes"),
            "/v2/market-quote/quotes",
        )
        with self.assertRaises(BrokerKeyViolation):
            assert_upstox_read_only("POST", "/v2/order/place")
        with self.assertRaises(BrokerKeyViolation):
            assert_upstox_read_only("GET", "/v2/order/details")
        with self.assertRaises(BrokerKeyViolation):
            UpstoxReadOnlyClient().place_order(symbol="RELIANCE", qty=1)

    def test_no_llm_isolation_blocks_loaded_llm_sdk(self) -> None:
        fake_mod = types.ModuleType("openai")
        sys.modules["openai"] = fake_mod
        try:
            with self.assertRaises(IsolationViolationError):
                enforce_no_llm_isolation(strict_env=True)
        finally:
            sys.modules.pop("openai", None)


if __name__ == "__main__":
    unittest.main()
