"""Adversarial defense layer: crisis mode, A+B cross-verification, and poison scanning."""

from defense.crisis import (
    CRISIS_CONFIDENCE_CAP_PCT,
    is_crisis_mode_active,
    resolve_crisis,
    trigger_crisis,
)
from defense.poison import ingest_and_audit_document, scan_poison_text
from defense.repository import DefenseRepository
from defense.verifier import (
    OFFICIAL_PRIMARY_DOMAINS,
    UNVERIFIED_TIMEOUT_LOG,
    CrossVerifier,
    OfficialCircularEvidence,
    SecondaryNewsEvidence,
)

__all__ = [
    "CRISIS_CONFIDENCE_CAP_PCT",
    "CrossVerifier",
    "DefenseRepository",
    "OFFICIAL_PRIMARY_DOMAINS",
    "OfficialCircularEvidence",
    "SecondaryNewsEvidence",
    "UNVERIFIED_TIMEOUT_LOG",
    "ingest_and_audit_document",
    "is_crisis_mode_active",
    "resolve_crisis",
    "scan_poison_text",
    "trigger_crisis",
]
