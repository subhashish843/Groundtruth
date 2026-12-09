"""Configuration and strict no-LLM isolation checks for the ingestor worker."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

FORBIDDEN_LLM_MODULES: tuple[str, ...] = (
    "openai",
    "anthropic",
    "google.generativeai",
    "google.genai",
    "langchain",
    "langchain_core",
    "langchain_community",
    "llama_index",
    "litellm",
    "cohere",
    "mistralai",
    "groq",
    "transformers",
)

FORBIDDEN_LLM_ENV_VARS: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "MISTRAL_API_KEY",
    "COHERE_API_KEY",
    "HUGGINGFACEHUB_API_TOKEN",
    "AZURE_OPENAI_API_KEY",
)


class IsolationViolationError(RuntimeError):
    """Raised when the isolated ingestor detects prohibited LLM modules or credentials."""


def enforce_no_llm_isolation(*, strict_env: bool | None = None) -> dict[str, object]:
    """Verify the ingestor process has zero LLM SDKs loaded and no LLM credentials.

    In strict mode (enabled inside Docker via STRICT_NO_LLM_ENV=true), any LLM API key
    present in the process environment aborts startup. In non-strict local mode, any
    inherited shell LLM keys are scrubbed from os.environ so the worker holds none.
    """
    loaded_forbidden = [
        mod
        for mod in FORBIDDEN_LLM_MODULES
        if mod in sys.modules or any(k.startswith(f"{mod}.") for k in sys.modules)
    ]
    if loaded_forbidden:
        raise IsolationViolationError(
            f"Forbidden LLM modules loaded in isolated ingestor: {loaded_forbidden}"
        )

    if strict_env is None:
        strict_env = os.environ.get("STRICT_NO_LLM_ENV", "false").lower() == "true"

    present_env = [var for var in FORBIDDEN_LLM_ENV_VARS if os.environ.get(var)]
    if present_env and strict_env:
        raise IsolationViolationError(
            f"Forbidden LLM environment variables detected in ingestor: {present_env}"
        )

    scrubbed: list[str] = []
    for var in present_env:
        os.environ.pop(var, None)
        scrubbed.append(var)

    return {
        "llm_access": False,
        "strict_env": strict_env,
        "scrubbed_env_vars": scrubbed,
    }


@dataclass(frozen=True)
class IngestorConfig:
    """Runtime settings for the isolated ingestor service."""

    database_url: str
    host: str = "0.0.0.0"
    port: int = 8001
    paper_only: bool = True
    strict_no_llm_env: bool = False
    request_timeout_seconds: int = 20

    @classmethod
    def from_env(cls) -> "IngestorConfig":
        """Build configuration from environment variables."""
        return cls(
            database_url=os.environ.get(
                "DATABASE_URL",
                "postgresql://postgres:postgres@localhost:5432/retail_investment",
            ),
            host=os.environ.get("INGESTOR_HOST", "0.0.0.0"),
            port=int(os.environ.get("INGESTOR_PORT", "8001")),
            paper_only=True,
            strict_no_llm_env=os.environ.get("STRICT_NO_LLM_ENV", "false").lower() == "true",
            request_timeout_seconds=int(os.environ.get("INGESTOR_TIMEOUT", "20")),
        )
