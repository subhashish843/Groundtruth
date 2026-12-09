"""Verify PostgreSQL migration definitions and strict no-LLM dependency isolation."""

from __future__ import annotations

import unittest
from pathlib import Path

from ingestor.config import FORBIDDEN_LLM_MODULES

ROOT = Path(__file__).resolve().parent.parent


class TestMigrationsAndIsolation(unittest.TestCase):
    def test_initial_schema_columns_and_constraints(self) -> None:
        sql = (ROOT / "migrations" / "001_initial_schema.sql").read_text(encoding="utf-8")
        for required_token in (
            "CREATE TABLE IF NOT EXISTS evidence_cards",
            "card_id",
            "source_type",
            "source_url",
            "source_hash",
            "retrieval_time",
            "page_or_para",
            "raw_passage",
            "claim_tag",
            "status",
            "agent_notes",
            "('verified', 'contested', 'unverified', 'injected')",
            "CREATE OR REPLACE VIEW safe_evidence_cards",
            "WHERE status <> 'injected'",
            "CREATE TABLE IF NOT EXISTS portfolio_state",
            "ticker",
            "position_pct",
            "sector",
            "entry_price",
            "entry_date",
            "('open', 'closed')",
            "simulated",
            "CHECK (simulated = TRUE)",
            "CREATE TABLE IF NOT EXISTS verification_queue",
            "event_id",
            "raw_headline",
            "check_status",
            "('pending', 'confirmed', 'fake')",
            "official_source_matched",
        ):
            self.assertIn(required_token, sql)

    def test_hard_constraint_triggers_present(self) -> None:
        sql = (ROOT / "migrations" / "002_hard_constraints.sql").read_text(encoding="utf-8")
        self.assertIn("enforce_paper_only_portfolio", sql)
        self.assertIn("trg_portfolio_state_paper_only", sql)
        self.assertIn("PAPER_ONLY_VIOLATION", sql)
        self.assertIn("BROKER_KEY_VIOLATION", sql)
        self.assertIn("quarantine_injected_evidence", sql)
        self.assertIn("trg_evidence_cards_quarantine_guard", sql)

    def test_ingestor_requirements_have_zero_llm_sdks(self) -> None:
        reqs = (ROOT / "ingestor" / "requirements.txt").read_text(encoding="utf-8").lower()
        for mod in FORBIDDEN_LLM_MODULES:
            pkg_root = mod.split(".")[0].replace("_", "-")
            self.assertNotIn(pkg_root, reqs)
            self.assertNotIn(mod.split(".")[0], reqs)

    def test_docker_compose_names_and_isolation(self) -> None:
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("postgres:", compose)
        self.assertIn("ingestor:", compose)
        self.assertIn("app:", compose)
        self.assertIn("ui:", compose)
        self.assertIn("container_name: ingestor", compose)
        self.assertIn('PAPER_ONLY: "true"', compose)
        self.assertIn('STRICT_NO_LLM_ENV: "true"', compose)

        ingestor_block = compose.split("  ingestor:", 1)[1].split("  app:", 1)[0]
        self.assertNotIn("OPENAI_API_KEY", ingestor_block)
        self.assertNotIn("GEMINI_API_KEY", ingestor_block)
        self.assertNotIn("UPSTOX_API_KEY", compose)


if __name__ == "__main__":
    unittest.main()
