"""JudgeAgent: evidence-bound synthesis of Bull, Bear, Risk, and verified cards into strict JSON."""

from __future__ import annotations

import json
import logging
from typing import Any, Sequence

from agents.base import (
    InjectedCardViolation,
    format_cards_for_prompt,
    validate_cited_cards,
)
from agents.llm import StructuredLLMProvider
from agents.repository import AgentRepository
from agents.schemas import (
    BearThesis,
    BullThesis,
    EvidenceCardRecord,
    JudgeVerdict,
    RiskState,
)

logger = logging.getLogger(__name__)

JUDGE_SYSTEM_PROMPT = (
    "You are an evidence-bound judge. You may only reference cards provided. "
    "If evidence conflicts, state the contradiction explicitly. Never invent URLs or passages. "
    "Return strictly valid JSON matching the JudgeVerdict schema."
)


class JudgeAgent:
    """Only LLM agent that synthesizes BullThesis, BearThesis, and verified evidence."""

    def __init__(self, repo: AgentRepository, llm_client: StructuredLLMProvider) -> None:
        self.repo = repo
        self.llm_client = llm_client

    def _prepare_cards(
        self,
        verified_cards: Sequence[EvidenceCardRecord] | None,
        *,
        include_flagged_unverified: bool,
    ) -> list[EvidenceCardRecord]:
        if verified_cards is None:
            return self.repo.fetch_filtered_cards(
                claim_tags=None,
                statuses=("verified",),
                include_flagged_unverified=include_flagged_unverified,
            )

        filtered: list[EvidenceCardRecord] = []
        for card in verified_cards:
            if card.status == "injected":
                logger.error("JudgeAgent input rejected: injected card_id=%s supplied", card.card_id)
                raise InjectedCardViolation(
                    f"JudgeAgent cannot accept card_id={card.card_id!r} with status='injected'"
                )
            if card.status == "verified":
                filtered.append(card)
            elif card.status == "unverified":
                notes = (card.agent_notes or "").lower()
                if include_flagged_unverified and "flag" in notes:
                    filtered.append(card)
            elif card.status == "contested":
                # Allow contested cards only when explicitly flagged/vetted
                notes = (card.agent_notes or "").lower()
                if include_flagged_unverified and "flag" in notes:
                    filtered.append(card)
        return filtered

    def _validate_and_apply_hard_rules(
        self,
        verdict: JudgeVerdict,
        *,
        allowed_ids: set[str],
        local_statuses: dict[str, str],
        risk_state: RiskState | None,
        pending_verifications: list[dict[str, Any]],
        global_crisis_active: bool = False,
    ) -> JudgeVerdict:
        # 1. Hard check: reject if ANY key_driver (or contradiction) cites status='injected'
        driver_card_ids = [cid for drv in verdict.key_drivers for cid in drv.cards]
        contradiction_card_ids = [cid for c in verdict.contradictions for cid in c.cards]
        all_cited = list(dict.fromkeys(driver_card_ids + contradiction_card_ids))

        db_statuses = self.repo.fetch_card_statuses(all_cited) if all_cited else {}
        for cid in driver_card_ids:
            status = db_statuses.get(cid) or local_statuses.get(cid)
            if status == "injected":
                logger.error(
                    "HARD RULE VIOLATION: JudgeAgent key_driver referenced status='injected' card_id=%s",
                    cid,
                )
                raise InjectedCardViolation(
                    f"JudgeAgent key_driver referenced injected card_id={cid!r}"
                )

        for cid in contradiction_card_ids:
            status = db_statuses.get(cid) or local_statuses.get(cid)
            if status == "injected":
                logger.error(
                    "HARD RULE VIOLATION: JudgeAgent contradiction referenced status='injected' card_id=%s",
                    cid,
                )
                raise InjectedCardViolation(
                    f"JudgeAgent contradiction referenced injected card_id={cid!r}"
                )

        validate_cited_cards(driver_card_ids, allowed_ids, self.repo, context="JudgeAgent.key_drivers")
        validate_cited_cards(contradiction_card_ids, allowed_ids, self.repo, context="JudgeAgent.contradictions")

        # 2. Hard check: global crisis_mode -> cap confidence at 30%; shock/pending -> cap at 40% & require BREAKING UNVERIFIED
        is_crisis = (
            global_crisis_active
            or verdict.shock_status == "crisis"
            or (risk_state is not None and risk_state.crisis_mode_active)
        )
        has_pending = len(pending_verifications) > 0

        if is_crisis or has_pending:
            new_shock = verdict.shock_status
            if global_crisis_active or (risk_state is not None and risk_state.crisis_mode_active):
                new_shock = "crisis"
            elif has_pending and new_shock == "verified":
                new_shock = "unverified"

            max_confidence = 30 if global_crisis_active else 40
            capped_confidence = min(verdict.forecast.confidence_pct, max_confidence)
            target_desc = verdict.forecast.target_description
            if "BREAKING UNVERIFIED" not in target_desc:
                target_desc = f"[BREAKING UNVERIFIED] {target_desc}"

            updated_forecast = verdict.forecast.model_copy(
                update={
                    "confidence_pct": capped_confidence,
                    "target_description": target_desc,
                }
            )
            verdict = verdict.model_copy(
                update={
                    "forecast": updated_forecast,
                    "shock_status": new_shock,
                }
            )

        return verdict

    def run(
        self,
        *,
        bull_thesis: BullThesis,
        bear_thesis: BearThesis,
        verified_cards: Sequence[EvidenceCardRecord] | None = None,
        risk_state: RiskState | None = None,
        ticker: str | None = None,
        include_flagged_unverified: bool = False,
    ) -> JudgeVerdict:
        """Synthesize BullThesis, BearThesis, and verified cards into strict JudgeVerdict."""
        cards = self._prepare_cards(
            verified_cards,
            include_flagged_unverified=include_flagged_unverified,
        )

        # Ensure theses themselves didn't smuggle any injected card_ids
        thesis_ids = list(dict.fromkeys(bull_thesis.supporting_cards + bear_thesis.contradicting_cards))
        thesis_statuses = self.repo.fetch_card_statuses(thesis_ids) if thesis_ids else {}
        for cid, st in thesis_statuses.items():
            if st == "injected":
                logger.error("HARD RULE VIOLATION: Upstream thesis cited injected card_id=%s", cid)
                raise InjectedCardViolation(f"Upstream thesis cited injected card_id={cid!r}")

        pending_verifications = self.repo.fetch_pending_verifications(ticker=ticker)
        global_crisis_active = bool(getattr(self.repo, "is_crisis_mode_active", lambda: False)())

        context_payload = {
            "ticker": ticker,
            "global_crisis_mode": global_crisis_active,
            "crisis_confidence_cap_pct": 30 if global_crisis_active else None,
            "bull_thesis": bull_thesis.model_dump(mode="json"),
            "bear_thesis": bear_thesis.model_dump(mode="json"),
            "risk_state": risk_state.model_dump(mode="json") if risk_state else None,
            "pending_verification_count": len(pending_verifications),
            "pending_headlines": [item.get("raw_headline") for item in pending_verifications[:5]],
        }

        user_prompt = (
            "Synthesize a final JudgeVerdict strictly grounded in the evidence cards and theses below.\n\n"
            f"CONTEXT:\n{json.dumps(context_payload, ensure_ascii=False, indent=2)}\n\n"
            f"VERIFIED_EVIDENCE_CARDS:\n{format_cards_for_prompt(cards)}"
        )

        verdict = self.llm_client.generate_structured(
            system_prompt=JUDGE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=JudgeVerdict,
        )

        allowed_ids = {c.card_id for c in cards} | set(thesis_ids)
        local_statuses = {c.card_id: c.status for c in cards}
        local_statuses.update(thesis_statuses)

        return self._validate_and_apply_hard_rules(
            verdict,
            allowed_ids=allowed_ids,
            local_statuses=local_statuses,
            risk_state=risk_state,
            pending_verifications=pending_verifications,
            global_crisis_active=global_crisis_active,
        )
