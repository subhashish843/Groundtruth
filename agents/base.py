"""Shared helpers and security exceptions for the 4-agent reasoning core."""

from __future__ import annotations

import json
import logging
from typing import Any, Sequence

from agents.schemas import EvidenceCardRecord

logger = logging.getLogger(__name__)


class InjectedCardViolation(PermissionError):
    """Raised when an agent input or output references a card with status='injected'."""


class EvidenceIntegrityError(ValueError):
    """Raised when an LLM cites a card_id that was not provided in its safe evidence set."""


def format_cards_for_prompt(cards: Sequence[EvidenceCardRecord]) -> str:
    """Serialize sanitized evidence cards into deterministic JSON for LLM prompts."""
    safe_records = []
    for card in cards:
        if card.status == "injected":
            logger.error("Blocked attempt to serialize injected card_id=%s into LLM prompt", card.card_id)
            raise InjectedCardViolation(f"Card {card.card_id} has status='injected' and cannot reach any LLM")
        safe_records.append(
            {
                "card_id": card.card_id,
                "source_type": card.source_type,
                "source_url": card.source_url,
                "page_or_para": card.page_or_para,
                "claim_tag": card.claim_tag,
                "status": card.status,
                "raw_passage": card.raw_passage,
            }
        )
    return json.dumps(safe_records, ensure_ascii=False, indent=2)


def validate_cited_cards(
    cited_ids: Sequence[str],
    allowed_ids: set[str],
    repo: Any | None,
    *,
    context: str,
) -> None:
    """Verify cited card_ids are non-injected and exist in the provided safe evidence set."""
    unique_ids = [str(cid) for cid in dict.fromkeys(cited_ids) if cid]
    if not unique_ids:
        return

    if repo is not None and hasattr(repo, "fetch_card_statuses"):
        statuses = repo.fetch_card_statuses(unique_ids)
        for cid in unique_ids:
            if statuses.get(cid) == "injected":
                logger.error(
                    "%s rejected: referenced card_id=%s has status='injected' in database",
                    context,
                    cid,
                )
                raise InjectedCardViolation(
                    f"{context} rejected: referenced card_id={cid!r} has status='injected'"
                )

    unknown = [cid for cid in unique_ids if cid not in allowed_ids]
    if unknown:
        logger.error(
            "%s rejected: referenced unprovided/fabricated card_ids=%s",
            context,
            unknown,
        )
        raise EvidenceIntegrityError(
            f"{context} rejected: cited card_ids not present in provided safe evidence: {unknown}"
        )
