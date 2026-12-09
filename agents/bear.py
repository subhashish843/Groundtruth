"""BearAgent: synthesizes verified/contested risk & negative evidence cards into BearThesis."""

from __future__ import annotations

from typing import Sequence

from agents.base import format_cards_for_prompt, validate_cited_cards
from agents.llm import StructuredLLMProvider
from agents.repository import AgentRepository
from agents.schemas import BearThesis, EvidenceCardRecord

BEAR_SYSTEM_PROMPT = (
    "You are BearAgent, a skeptical risk analyst examining ONLY verified or contested bearish/risk evidence cards. "
    "Cite ONLY card_id values present in the provided JSON list. Never invent URLs, facts, or card IDs. "
    "Return strictly valid JSON matching the BearThesis schema."
)


class BearAgent:
    """Synthesizes downside thesis and unresolved risks from bearish/risk/rumor cards."""

    CLAIM_TAGS: tuple[str, ...] = ("negative", "risk", "filing_negative", "rumor")
    STATUSES: tuple[str, ...] = ("verified", "contested")

    def __init__(self, repo: AgentRepository, llm_client: StructuredLLMProvider) -> None:
        self.repo = repo
        self.llm_client = llm_client

    def load_cards(self, card_ids: Sequence[str] | None = None) -> list[EvidenceCardRecord]:
        """Fetch filtered safe cards matching BearAgent's exact tag & status constraints."""
        return self.repo.fetch_filtered_cards(
            claim_tags=self.CLAIM_TAGS,
            statuses=self.STATUSES,
            card_ids=card_ids,
        )

    def run(self, card_ids: Sequence[str] | None = None) -> BearThesis:
        """Analyze filtered bearish cards and return validated BearThesis."""
        cards = self.load_cards(card_ids=card_ids)
        if not cards:
            return BearThesis(
                summary="No verified or contested negative, risk, filing_negative, or rumor cards available.",
                contradicting_cards=[],
                unresolved_risks=[],
            )

        user_prompt = (
            "Analyze the following verified/contested bearish evidence cards and produce a BearThesis JSON object:\n\n"
            f"{format_cards_for_prompt(cards)}"
        )
        thesis = self.llm_client.generate_structured(
            system_prompt=BEAR_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=BearThesis,
        )
        allowed_ids = {c.card_id for c in cards}
        validate_cited_cards(thesis.contradicting_cards, allowed_ids, self.repo, context="BearAgent")
        return thesis
