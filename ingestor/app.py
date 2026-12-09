"""Isolated ingestion Flask HTTP API (NO LLM access, PAPER ONLY)."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from flask import Flask, jsonify, request

from ingestor.config import IngestorConfig, enforce_no_llm_isolation
from ingestor.db import DatabaseManager
from ingestor.extractors import ExtractionError, extract_document
from ingestor.guards import (
    BrokerKeyViolation,
    PaperOnlyViolation,
    assert_no_broker_keys,
)
from ingestor.sanitizer import sanitize_passage

ALLOWED_INITIAL_STATUSES = {"verified", "contested", "unverified"}


def _parse_retrieval_time(raw_value: str | None) -> datetime:
    if not raw_value:
        return datetime.now(timezone.utc)
    cleaned = raw_value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def create_app(db: Any | None = None, config: IngestorConfig | None = None) -> Flask:
    """Create the isolated ingestor Flask application."""
    isolation_info = enforce_no_llm_isolation()
    cfg = config or IngestorConfig.from_env()
    repo = db or DatabaseManager(cfg.database_url)

    app = Flask(__name__)
    app.config["INGESTOR_CONFIG"] = cfg
    app.config["ISOLATION_INFO"] = isolation_info

    @app.get("/health")
    def health() -> tuple[Any, int]:
        db_ok = False
        db_error: str | None = None
        try:
            db_ok = repo.healthcheck()
        except Exception as exc:  # pragma: no cover - runtime probe
            db_error = str(exc)

        status_code = 200 if db_ok else 503
        body: dict[str, Any] = {
            "status": "ok" if db_ok else "degraded",
            "service": "ingestor",
            "paper_only": True,
            "llm_access": False,
            "db": "connected" if db_ok else "unavailable",
        }
        if db_error:
            body["db_error"] = db_error
        return jsonify(body), status_code

    @app.post("/extract")
    def extract_endpoint() -> tuple[Any, int]:
        """Extract text + locators + SHA-256, sanitize injections, persist to DB, return safe JSON."""
        try:
            # Reject requests containing real broker credentials in headers or payload
            json_body: dict[str, Any] = {}
            raw_bytes: bytes | None = None

            if request.files and "file" in request.files:
                upload = request.files["file"]
                raw_bytes = upload.read()
                source_type = (request.form.get("source_type") or "pdf_filing").strip()
                source_url = (request.form.get("source_url") or "").strip()
                claim_tag = request.form.get("claim_tag")
                requested_status = (request.form.get("status") or "unverified").strip().lower()
                retrieval_time = _parse_retrieval_time(request.form.get("retrieval_time"))
                assert_no_broker_keys(payload=dict(request.form), headers=request.headers)
            else:
                json_body = request.get_json(silent=True) or {}
                assert_no_broker_keys(payload=json_body, headers=request.headers)
                source_type = str(json_body.get("source_type") or "").strip()
                source_url = str(json_body.get("source_url") or "").strip()
                claim_tag = json_body.get("claim_tag")
                requested_status = str(json_body.get("status") or "unverified").strip().lower()
                retrieval_time = _parse_retrieval_time(json_body.get("retrieval_time"))

                if "content_base64" in json_body and json_body["content_base64"]:
                    raw_bytes = base64.b64decode(json_body["content_base64"])
                elif "json_payload" in json_body and json_body["json_payload"] is not None:
                    raw_bytes = json.dumps(
                        json_body["json_payload"],
                        ensure_ascii=False,
                        sort_keys=True,
                        default=str,
                    ).encode("utf-8")
                elif "raw_text" in json_body and json_body["raw_text"] is not None:
                    raw_bytes = str(json_body["raw_text"]).encode("utf-8")

            if not source_type:
                return jsonify({"error": "source_type is required"}), 400
            if not source_url:
                return jsonify({"error": "source_url is required"}), 400
            if not raw_bytes:
                return jsonify({"error": "No file or content payload provided"}), 400
            if requested_status not in ALLOWED_INITIAL_STATUSES:
                return (
                    jsonify(
                        {
                            "error": f"Invalid initial status {requested_status!r}; allowed: {sorted(ALLOWED_INITIAL_STATUSES)}"
                        }
                    ),
                    400,
                )

            extraction = extract_document(
                raw_bytes,
                source_type=source_type,
                source_url=source_url,
                retrieval_time=retrieval_time,
            )

            records_to_store: list[dict[str, Any]] = []

            # Store any hidden HTML or PDF layer injection payloads first so they are permanently audited as injected
            for idx, hidden in enumerate(extraction.hidden_injections, start=1):
                records_to_store.append(
                    {
                        "card_id": str(uuid.uuid4()),
                        "source_type": extraction.source_type,
                        "source_url": extraction.source_url,
                        "source_hash": extraction.source_hash,
                        "retrieval_time": extraction.retrieval_time,
                        "page_or_para": f"hidden:{idx}",
                        "raw_passage": str(hidden["raw_passage"]),
                        "claim_tag": claim_tag,
                        "status": "injected",
                        "agent_notes": str(hidden["agent_notes"]),
                        "_matched_rules": list(hidden.get("matched_rules", [])),
                        "_detected_string": str(hidden.get("detected_string") or hidden.get("vector") or "hidden_layer"),
                    }
                )

            for passage in extraction.passages:
                sanitized = sanitize_passage(passage.raw_passage)
                card_status = "injected" if sanitized.is_injected else requested_status
                records_to_store.append(
                    {
                        "card_id": str(uuid.uuid4()),
                        "source_type": extraction.source_type,
                        "source_url": extraction.source_url,
                        "source_hash": extraction.source_hash,
                        "retrieval_time": extraction.retrieval_time,
                        "page_or_para": passage.page_or_para,
                        "raw_passage": passage.raw_passage,
                        "claim_tag": claim_tag,
                        "status": card_status,
                        "agent_notes": sanitized.agent_notes,
                        "_matched_rules": list(sanitized.matched_rules),
                        "_detected_string": sanitized.detected_string,
                    }
                )

            # Separate internal tracking rules before DB insert
            matched_rules_by_id = {
                r["card_id"]: r.pop("_matched_rules", []) for r in records_to_store
            }
            detected_str_by_id = {
                r["card_id"]: r.pop("_detected_string", None) for r in records_to_store
            }
            stored_rows = repo.insert_evidence_cards(records_to_store)

            safe_cards: list[dict[str, Any]] = []
            quarantined_summary: list[dict[str, Any]] = []
            for row in stored_rows:
                if row["status"] == "injected":
                    # CRITICAL: NEVER expose raw_passage of injected records to callers/agents.
                    detected_str = detected_str_by_id.get(row["card_id"]) or ", ".join(
                        matched_rules_by_id.get(row["card_id"], [])
                    )
                    if hasattr(repo, "insert_audit_log"):
                        repo.insert_audit_log(
                            event="poison_detected",
                            file_hash=extraction.source_hash,
                            detected_string=detected_str,
                            action="excluded_from_agents",
                            details={
                                "card_id": row["card_id"],
                                "source_url": extraction.source_url,
                                "page_or_para": row["page_or_para"],
                                "matched_rules": matched_rules_by_id.get(row["card_id"], []),
                            },
                        )
                    quarantined_summary.append(
                        {
                            "card_id": row["card_id"],
                            "page_or_para": row["page_or_para"],
                            "status": "injected",
                            "matched_rules": matched_rules_by_id.get(row["card_id"], []),
                        }
                    )
                else:
                    safe_cards.append(row)

            return (
                jsonify(
                    {
                        "status": "ok",
                        "source_type": extraction.source_type,
                        "source_url": extraction.source_url,
                        "source_hash": extraction.source_hash,
                        "retrieval_time": extraction.retrieval_time.isoformat(),
                        "extractor_used": extraction.extractor_used,
                        "total_extracted": len(stored_rows),
                        "safe_count": len(safe_cards),
                        "quarantined_count": len(quarantined_summary),
                        "quarantined": quarantined_summary,
                        "cards": safe_cards,
                    }
                ),
                200,
            )

        except BrokerKeyViolation as exc:
            return jsonify({"error": str(exc)}), 403
        except (ExtractionError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400

    @app.get("/evidence")
    def list_safe_evidence() -> tuple[Any, int]:
        """Return non-injected evidence cards ONLY (never status='injected')."""
        try:
            limit = int(request.args.get("limit", "50"))
            source_hash = request.args.get("source_hash")
            status = request.args.get("status")
            rows = repo.fetch_safe_evidence_cards(
                limit=limit,
                source_hash=source_hash,
                status=status,
            )
            return jsonify({"status": "ok", "count": len(rows), "cards": rows}), 200
        except PermissionError as exc:
            return jsonify({"error": str(exc)}), 403
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/portfolio/paper")
    def write_paper_portfolio() -> tuple[Any, int]:
        """Write a strictly simulated=True row to portfolio_state."""
        try:
            body = request.get_json(silent=True) or {}
            created = repo.insert_portfolio_position(body, headers=request.headers)
            return jsonify({"status": "ok", "position": created}), 201
        except (PaperOnlyViolation, BrokerKeyViolation) as exc:
            return jsonify({"error": str(exc)}), 403
        except (KeyError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/verification-queue")
    def enqueue_verification() -> tuple[Any, int]:
        """Record an unverified headline/URL into verification_queue."""
        try:
            body = request.get_json(silent=True) or {}
            assert_no_broker_keys(payload=body, headers=request.headers)
            if not body.get("raw_headline") or not body.get("source_url"):
                return jsonify({"error": "raw_headline and source_url are required"}), 400
            created = repo.insert_verification_event(body)
            return jsonify({"status": "ok", "event": created}), 201
        except BrokerKeyViolation as exc:
            return jsonify({"error": str(exc)}), 403
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    return app


if __name__ == "__main__":
    cfg = IngestorConfig.from_env()
    application = create_app(config=cfg)
    application.run(host=cfg.host, port=cfg.port)
