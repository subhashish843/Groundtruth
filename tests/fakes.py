"""In-memory repository mirroring PostgreSQL schema constraints and triggers for unit tests."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

from ingestor.guards import assert_paper_only_portfolio_write, scan_for_broker_keys
from ingestor.sanitizer import sanitize_passage


class InMemoryRepo:
    """In-memory test double enforcing the same rules as PostgreSQL migrations 001/002."""

    def __init__(self) -> None:
        self.evidence_cards: list[dict[str, Any]] = []
        self.portfolio_state: list[dict[str, Any]] = []
        self.verification_queue: list[dict[str, Any]] = []
        self.audit_logs: list[dict[str, Any]] = []

    def healthcheck(self) -> bool:
        return True

    def insert_evidence_cards(self, cards: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        stored: list[dict[str, Any]] = []
        for card in cards:
            row = {
                "card_id": str(card.get("card_id") or uuid.uuid4()),
                "source_type": card["source_type"],
                "source_url": card["source_url"],
                "source_hash": card["source_hash"],
                "retrieval_time": (
                    card["retrieval_time"].isoformat()
                    if isinstance(card.get("retrieval_time"), datetime)
                    else str(card.get("retrieval_time") or datetime.now(timezone.utc).isoformat())
                ),
                "page_or_para": card["page_or_para"],
                "raw_passage": card["raw_passage"],
                "claim_tag": card.get("claim_tag"),
                "status": card.get("status", "unverified"),
                "agent_notes": card.get("agent_notes"),
            }
            # Mirror DB defense-in-depth trigger
            if sanitize_passage(row["raw_passage"]).is_injected:
                row["status"] = "injected"
            self.evidence_cards.append(row)
            stored.append(dict(row))
        return stored

    def fetch_safe_evidence_cards(
        self,
        *,
        limit: int = 100,
        source_hash: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        if status == "injected":
            raise PermissionError("Quarantined status='injected' cards cannot be passed to downstream callers")
        results = [r for r in self.evidence_cards if r["status"] != "injected"]
        if source_hash:
            results = [r for r in results if r["source_hash"] == source_hash]
        if status:
            results = [r for r in results if r["status"] == status]
        return [dict(r) for r in results[:limit]]

    def insert_portfolio_position(
        self,
        position: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        validated = assert_paper_only_portfolio_write(
            position,
            headers=headers,
            env=env,
            check_env=env is not None,
        )
        if scan_for_broker_keys(payload=validated, headers=headers, env=env, check_env=env is not None):
            raise PermissionError("Broker key violation")
        row = {
            "position_id": str(uuid.uuid4()),
            "ticker": validated["ticker"],
            "position_pct": float(validated["position_pct"]),
            "sector": validated["sector"],
            "entry_price": float(validated["entry_price"]),
            "entry_date": str(validated.get("entry_date") or datetime.now(timezone.utc).isoformat()),
            "status": validated.get("status", "open"),
            "simulated": True,
            "broker_mode": "PAPER_ONLY",
            "audit_metadata": validated.get("audit_metadata") or {"upstox_mode": "READ_ONLY"},
        }
        self.portfolio_state.append(row)
        return dict(row)

    def insert_verification_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        row = {
            "event_id": str(uuid.uuid4()),
            "raw_headline": event["raw_headline"],
            "source_url": event["source_url"],
            "check_status": event.get("check_status", "pending"),
            "official_source_matched": bool(event.get("official_source_matched", False)),
            "source_hash": event.get("source_hash"),
            "created_at": now,
            "updated_at": now,
        }
        self.verification_queue.append(row)
        return dict(row)

    def insert_audit_log(
        self,
        *,
        event: str,
        file_hash: str | None,
        detected_string: str | None,
        action: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = {
            "audit_id": str(uuid.uuid4()),
            "event": event,
            "file_hash": file_hash,
            "detected_string": detected_string,
            "action": action,
            "details": dict(details or {}),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.audit_logs.append(row)
        return dict(row)
