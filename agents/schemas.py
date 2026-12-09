"""Pydantic v2 data contracts for the 4-agent reasoning core (strict JSON schemas)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EvidenceCardRecord(BaseModel):
    """Sanitized projection of a row from evidence_cards (never status='injected')."""

    model_config = ConfigDict(extra="ignore")

    card_id: str
    source_type: str
    source_url: str
    source_hash: str
    retrieval_time: datetime | str
    page_or_para: str
    raw_passage: str
    claim_tag: str | None = None
    status: Literal["verified", "contested", "unverified", "injected"]
    agent_notes: str | None = None


class BullThesis(BaseModel):
    """Structured output returned by BullAgent."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=1)
    supporting_cards: list[str] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)


class BearThesis(BaseModel):
    """Structured output returned by BearAgent."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=1)
    contradicting_cards: list[str] = Field(default_factory=list)
    unresolved_risks: list[str] = Field(default_factory=list)


class RiskState(BaseModel):
    """Deterministic portfolio and market-volatility risk assessment from RiskAgent."""

    model_config = ConfigDict(extra="forbid")

    sector_exposure_pct: dict[str, float] = Field(default_factory=dict)
    drawdown_pct: float = Field(..., ge=0.0)
    crisis_mode_active: bool
    allowed_action: Literal["EXECUTE", "BLOCK", "REDUCE"]


class Forecast(BaseModel):
    """Directional forecast block inside JudgeVerdict."""

    model_config = ConfigDict(extra="forbid")

    direction: Literal["up", "down", "neutral"]
    confidence_pct: int = Field(..., ge=0, le=100)
    horizon_weeks: int = Field(..., ge=1)
    target_description: str = Field(..., min_length=1)


class KeyDriver(BaseModel):
    """Evidence-backed driver cited by JudgeAgent."""

    model_config = ConfigDict(extra="forbid")

    claim: str = Field(..., min_length=1)
    cards: list[str] = Field(default_factory=list)
    weight: Literal["high", "medium", "low"]


class Contradiction(BaseModel):
    """Explicitly surfaced conflict across bull/bear evidence."""

    model_config = ConfigDict(extra="forbid")

    claim: str = Field(..., min_length=1)
    cards: list[str] = Field(default_factory=list)
    resolution: Literal["not_resolved", "bear_wins", "bull_wins"]


class JudgeVerdict(BaseModel):
    """Strict structured JSON schema produced by JudgeAgent."""

    model_config = ConfigDict(extra="forbid")

    forecast: Forecast
    key_drivers: list[KeyDriver] = Field(default_factory=list)
    contradictions: list[Contradiction] = Field(default_factory=list)
    uncertainty_note: str = Field(..., min_length=1)
    shock_status: Literal["verified", "unverified", "crisis"]
