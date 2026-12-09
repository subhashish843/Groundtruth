"""Crisis mode activation, resolution, and global state checks."""

from __future__ import annotations

import logging
from typing import Any

from defense.repository import DefenseRepository

logger = logging.getLogger(__name__)

CRISIS_CONFIDENCE_CAP_PCT = 30


def trigger_crisis(
    event_headline: str,
    source_url: str,
    *,
    source_hash: str | None = None,
    repo: DefenseRepository | None = None,
    database_url: str | None = None,
) -> dict[str, Any]:
    """Trigger global crisis mode on a breaking unverified shock.

    1. Inserts headline into verification_queue with check_status='pending'.
    2. Sets global_state crisis_mode=True.
    3. Halts RiskController EXECUTE actions immediately (checked in RiskController).
    4. Notifies JudgeAgent to cap confidence at 30% until resolved.
    """
    active_repo = repo or DefenseRepository(database_url=database_url)
    event_row = active_repo.insert_verification_event(
        raw_headline=event_headline,
        source_url=source_url,
        source_hash=source_hash,
        check_status="pending",
        official_source_matched=False,
    )
    state_row = active_repo.set_crisis_mode(
        active=True,
        event_id=event_row["event_id"],
        headline=event_headline,
        source_url=source_url,
    )
    active_repo.insert_audit_log(
        event="crisis_triggered",
        file_hash=source_hash,
        detected_string=event_headline[:200],
        action="halt_execute_and_cap_judge_30",
        details={"event_id": event_row["event_id"], "source_url": source_url},
    )
    logger.warning(
        "CRISIS MODE ACTIVATED: event_id=%s headline=%r; RiskController EXECUTE halted and JudgeAgent capped at %d%%",
        event_row["event_id"],
        event_headline,
        CRISIS_CONFIDENCE_CAP_PCT,
    )
    return {
        "crisis_mode": True,
        "judge_confidence_cap": CRISIS_CONFIDENCE_CAP_PCT,
        "risk_execute_halted": True,
        "event": event_row,
        "global_state": state_row,
    }


def resolve_crisis(
    *,
    resolution_note: str = "resolved",
    repo: DefenseRepository | None = None,
    database_url: str | None = None,
) -> dict[str, Any]:
    """Clear global crisis_mode once verified or manually cleared."""
    active_repo = repo or DefenseRepository(database_url=database_url)
    state_row = active_repo.set_crisis_mode(active=False)
    active_repo.insert_audit_log(
        event="crisis_resolved",
        action="resume_normal_risk_rules",
        details={"resolution_note": resolution_note},
    )
    return {
        "crisis_mode": False,
        "global_state": state_row,
        "resolution_note": resolution_note,
    }


def is_crisis_mode_active(
    *,
    repo: DefenseRepository | None = None,
    database_url: str | None = None,
) -> bool:
    """Return True if global_state crisis_mode is active."""
    active_repo = repo or DefenseRepository(database_url=database_url)
    return active_repo.is_crisis_mode_active()
