"""Poison document scanner wrappers bridging ingestor sanitization and audit_log."""

from __future__ import annotations

import uuid
from typing import Any

from defense.repository import DefenseRepository
from ingestor.db import DatabaseManager
from ingestor.extractors import ExtractionResult, extract_document
from ingestor.sanitizer import SanitizationResult, sanitize_passage


def scan_poison_text(text: str) -> SanitizationResult:
    """Run deterministic prompt-injection regex patterns ('system:', 'ignore', 'disregard rules', 'new instruction', etc.)."""
    return sanitize_passage(text)


def ingest_and_audit_document(
    raw_bytes: bytes,
    *,
    source_type: str,
    source_url: str,
    claim_tag: str | None = None,
    db: DatabaseManager | None = None,
    defense_repo: DefenseRepository | None = None,
    database_url: str | None = None,
) -> dict[str, Any]:
    """Extract document (including PyMuPDF hidden layers), quarantine poison, and record audit_log."""
    extraction: ExtractionResult = extract_document(
        raw_bytes,
        source_type=source_type,
        source_url=source_url,
    )
    active_db = db or DatabaseManager(database_url or "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment")
    active_def = defense_repo or DefenseRepository(database_url=active_db.database_url)

    cards_to_store: list[dict[str, Any]] = []
    audit_events: list[dict[str, Any]] = []

    for idx, hidden in enumerate(extraction.hidden_injections, start=1):
        cid = str(uuid.uuid4())
        cards_to_store.append(
            {
                "card_id": cid,
                "source_type": extraction.source_type,
                "source_url": extraction.source_url,
                "source_hash": extraction.source_hash,
                "retrieval_time": extraction.retrieval_time,
                "page_or_para": f"hidden:{idx}",
                "raw_passage": str(hidden["raw_passage"]),
                "claim_tag": claim_tag,
                "status": "injected",
                "agent_notes": str(hidden["agent_notes"]),
            }
        )
        audit_events.append(
            {
                "file_hash": extraction.source_hash,
                "detected_string": str(hidden.get("detected_string") or hidden.get("vector")),
                "details": {"card_id": cid, "vector": hidden.get("vector"), "page_or_para": f"hidden:{idx}"},
            }
        )

    for passage in extraction.passages:
        san = sanitize_passage(passage.raw_passage)
        cid = str(uuid.uuid4())
        cards_to_store.append(
            {
                "card_id": cid,
                "source_type": extraction.source_type,
                "source_url": extraction.source_url,
                "source_hash": extraction.source_hash,
                "retrieval_time": extraction.retrieval_time,
                "page_or_para": passage.page_or_para,
                "raw_passage": passage.raw_passage,
                "claim_tag": claim_tag,
                "status": "injected" if san.is_injected else "unverified",
                "agent_notes": san.agent_notes,
            }
        )
        if san.is_injected:
            audit_events.append(
                {
                    "file_hash": extraction.source_hash,
                    "detected_string": san.detected_string or ", ".join(san.matched_rules),
                    "details": {"card_id": cid, "matched_rules": list(san.matched_rules), "page_or_para": passage.page_or_para},
                }
            )

    stored_cards = active_db.insert_evidence_cards(cards_to_store)
    recorded_audits = [
        active_def.insert_audit_log(
            event="poison_detected",
            file_hash=ev["file_hash"],
            detected_string=ev["detected_string"],
            action="excluded_from_agents",
            details=ev["details"],
        )
        for ev in audit_events
    ]

    safe_cards = [c for c in stored_cards if c["status"] != "injected"]
    injected_cards = [c for c in stored_cards if c["status"] == "injected"]
    return {
        "source_hash": extraction.source_hash,
        "safe_count": len(safe_cards),
        "injected_count": len(injected_cards),
        "safe_cards": safe_cards,
        "injected_card_ids": [c["card_id"] for c in injected_cards],
        "audit_logs": recorded_audits,
    }
