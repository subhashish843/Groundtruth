"""BullAgent: synthesizes verified positive/growth evidence cards into BullThesis."""

from __future__ import annotations

from typing import Sequence

from agents.base import format_cards_for_prompt, validate_cited_cards
from agents.llm import StructuredLLMProvider
from agents.repository import AgentRepository
from agents.schemas import BullThesis, EvidenceCardRecord

BULL_SYSTEM_PROMPT = (
    "You are BullAgent, a disciplined equity analyst examining ONLY verified bullish evidence cards. "
    "Cite ONLY card_id values present in the provided JSON list. Never invent URLs, facts, or card IDs. "
    "Return strictly valid JSON matching the BullThesis schema."
)


class BullAgent:
    """Synthesizes supporting thesis from verified positive/growth/filing_positive cards."""

    CLAIM_TAGS: tuple[str, ...] = ("positive", "growth", "filing_positive")
    STATUSES: tuple[str, ...] = ("verified",)

    def __init__(self, repo: AgentRepository, llm_client: StructuredLLMProvider) -> None:
        self.repo = repo
        self.llm_client = llm_client

    def load_cards(self, card_ids: Sequence[str] | None = None) -> list[EvidenceCardRecord]:
        """Fetch filtered safe cards matching BullAgent's exact tag & status constraints."""
        return self.repo.fetch_filtered_cards(
            claim_tags=self.CLAIM_TAGS,
            statuses=self.STATUSES,
            card_ids=card_ids,
        )

    def run(self, card_ids: Sequence[str] | None = None) -> BullThesis:
        """Analyze filtered bullish cards and return validated BullThesis."""
        cards = self.load_cards(card_ids=card_ids)
        if not cards:
            return BullThesis(
                summary="No verified positive, growth, or filing_positive evidence cards available.",
                supporting_cards=[],
                confidence=0.0,
            )

        user_prompt = (
            "Analyze the following verified bullish evidence cards and produce a BullThesis JSON object:\n\n"
            f"{format_cards_for_prompt(cards)}"
        )
        thesis = self.llm_client.generate_structured(
            system_prompt=BULL_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=BullThesis,
        )
        allowed_ids = {c.card_id for c in cards}
        validate_cited_cards(thesis.supporting_cards, allowed_ids, self.repo, context="BullAgent")
        return thesis
