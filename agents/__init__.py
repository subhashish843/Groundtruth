"""Pure Python + Pydantic 4-agent reasoning core (structured JSON mode only)."""

from agents.base import EvidenceIntegrityError, InjectedCardViolation
from agents.bear import BearAgent
from agents.bull import BullAgent
from agents.judge import JUDGE_SYSTEM_PROMPT, JudgeAgent
from agents.llm import (
    HTTPJsonLLMClient,
    LLMConfigurationError,
    StructuredLLMProvider,
    StructuredOutputError,
)
from agents.pipeline import judge, run_reasoning_pipeline
from agents.repository import AgentRepository
from agents.risk import RiskAgent
from agents.schemas import (
    BearThesis,
    BullThesis,
    Contradiction,
    EvidenceCardRecord,
    Forecast,
    JudgeVerdict,
    KeyDriver,
    RiskState,
)

__all__ = [
    "AgentRepository",
    "BearAgent",
    "BearThesis",
    "BullAgent",
    "BullThesis",
    "Contradiction",
    "EvidenceCardRecord",
    "EvidenceIntegrityError",
    "Forecast",
    "HTTPJsonLLMClient",
    "InjectedCardViolation",
    "JUDGE_SYSTEM_PROMPT",
    "JudgeAgent",
    "JudgeVerdict",
    "KeyDriver",
    "LLMConfigurationError",
    "RiskAgent",
    "RiskState",
    "StructuredLLMProvider",
    "StructuredOutputError",
    "judge",
    "run_reasoning_pipeline",
]
