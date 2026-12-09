"""Top-level orchestration pipeline exposing judge() returning strict JudgeVerdict JSON."""

from __future__ import annotations

from typing import Any, Sequence

from agents.bear import BearAgent
from agents.bull import BullAgent
from agents.judge import JudgeAgent
from agents.llm import HTTPJsonLLMClient, StructuredLLMProvider
from agents.repository import AgentRepository
from agents.risk import RiskAgent
from agents.schemas import BearThesis, BullThesis, JudgeVerdict, RiskState
from clients.yfinance_client import SourceDocument


def run_reasoning_pipeline(
    ticker: str = "RELIANCE.NS",
    *,
    database_url: str | None = None,
    repo: AgentRepository | None = None,
    llm_client: StructuredLLMProvider | None = None,
    bull_card_ids: Sequence[str] | None = None,
    bear_card_ids: Sequence[str] | None = None,
    market_doc: SourceDocument | None = None,
    include_flagged_unverified: bool = False,
) -> tuple[BullThesis, BearThesis, RiskState, JudgeVerdict]:
    """Execute BullAgent, BearAgent, RiskAgent, and JudgeAgent end-to-end."""
    active_repo = repo or AgentRepository(database_url=database_url)
    active_llm = llm_client or HTTPJsonLLMClient()

    bull_thesis = BullAgent(active_repo, active_llm).run(card_ids=bull_card_ids)
    bear_thesis = BearAgent(active_repo, active_llm).run(card_ids=bear_card_ids)
    risk_state = RiskAgent(active_repo).run(ticker=ticker, market_doc=market_doc)

    verdict = JudgeAgent(active_repo, active_llm).run(
        bull_thesis=bull_thesis,
        bear_thesis=bear_thesis,
        risk_state=risk_state,
        ticker=ticker,
        include_flagged_unverified=include_flagged_unverified,
    )
    return bull_thesis, bear_thesis, risk_state, verdict


def judge(
    ticker: str = "RELIANCE.NS",
    *,
    database_url: str | None = None,
    repo: AgentRepository | None = None,
    llm_client: StructuredLLMProvider | None = None,
    bull_card_ids: Sequence[str] | None = None,
    bear_card_ids: Sequence[str] | None = None,
    market_doc: SourceDocument | None = None,
    include_flagged_unverified: bool = False,
) -> dict[str, Any]:
    """Run all 4 agents and return the strict JudgeVerdict JSON dictionary."""
    _, _, _, verdict = run_reasoning_pipeline(
        ticker=ticker,
        database_url=database_url,
        repo=repo,
        llm_client=llm_client,
        bull_card_ids=bull_card_ids,
        bear_card_ids=bear_card_ids,
        market_doc=market_doc,
        include_flagged_unverified=include_flagged_unverified,
    )
    return verdict.model_dump(mode="json")
