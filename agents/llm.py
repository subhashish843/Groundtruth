"""Pure Python + Pydantic structured JSON mode LLM client (no agent frameworks)."""

from __future__ import annotations

import os
from typing import Any, Protocol, TypeVar

import requests
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLMConfigurationError(RuntimeError):
    """Raised when no LLM provider credentials or client are configured."""


class StructuredOutputError(ValueError):
    """Raised when an LLM fails to return valid JSON matching the Pydantic schema."""


class StructuredLLMProvider(Protocol):
    """Protocol for structured JSON-only LLM callers."""

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        """Execute an LLM call constrained strictly to response_model JSON schema."""
        ...


def _normalize_strict_openai_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Ensure OpenAI strict json_schema requirements (additionalProperties=false, all props required)."""
    cloned = dict(schema)
    if cloned.get("type") == "object" and "properties" in cloned:
        cloned["additionalProperties"] = False
        cloned["required"] = list(cloned["properties"].keys())
        cloned["properties"] = {
            k: _normalize_strict_openai_schema(v)
            for k, v in cloned["properties"].items()
        }
    if "items" in cloned and isinstance(cloned["items"], dict):
        cloned["items"] = _normalize_strict_openai_schema(cloned["items"])
    if "$defs" in cloned and isinstance(cloned["$defs"], dict):
        cloned["$defs"] = {
            k: _normalize_strict_openai_schema(v)
            for k, v in cloned["$defs"].items()
        }
    return cloned


class HTTPJsonLLMClient:
    """Framework-free HTTP client calling Gemini or OpenAI-compatible APIs in strict JSON mode."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: int = 45,
        temperature: float = 0.0,
    ) -> None:
        resolved_provider = (provider or os.environ.get("LLM_PROVIDER", "")).strip().lower()
        openai_key = api_key if resolved_provider == "openai" else os.environ.get("OPENAI_API_KEY")
        gemini_key = (
            api_key
            if resolved_provider == "gemini"
            else (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        )

        if not resolved_provider:
            if openai_key:
                resolved_provider = "openai"
            elif gemini_key:
                resolved_provider = "gemini"

        if resolved_provider == "openai":
            self.api_key = api_key or openai_key or ""
            self.model = model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
            self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        elif resolved_provider == "gemini":
            self.api_key = api_key or gemini_key or ""
            self.model = model or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
            self.base_url = (
                base_url
                or os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")
            ).rstrip("/")
        else:
            raise LLMConfigurationError(
                "No structured LLM provider configured. Set OPENAI_API_KEY or GEMINI_API_KEY, "
                "or pass a custom StructuredLLMProvider instance."
            )

        if not self.api_key:
            raise LLMConfigurationError(f"Missing API key for provider={resolved_provider!r}")

        self.provider = resolved_provider
        self.timeout = timeout
        self.temperature = temperature

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        """Invoke configured LLM strictly in JSON-schema mode and validate via Pydantic."""
        raw_schema = response_model.model_json_schema()

        if self.provider == "openai":
            strict_schema = _normalize_strict_openai_schema(raw_schema)
            payload = {
                "model": self.model,
                "temperature": self.temperature,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": response_model.__name__,
                        "strict": True,
                        "schema": strict_schema,
                    },
                },
            }
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            raw_json = data["choices"][0]["message"]["content"]
        elif self.provider == "gemini":
            payload = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": self.temperature,
                    "responseMimeType": "application/json",
                    "responseJsonSchema": raw_schema,
                },
            }
            resp = requests.post(
                f"{self.base_url}/models/{self.model}:generateContent",
                headers={
                    "x-goog-api-key": self.api_key,
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            raw_json = data["candidates"][0]["content"]["parts"][0]["text"]
        else:  # pragma: no cover - guarded in __init__
            raise LLMConfigurationError(f"Unsupported provider: {self.provider!r}")

        try:
            return response_model.model_validate_json(raw_json)
        except ValidationError as exc:
            raise StructuredOutputError(
                f"LLM response failed Pydantic validation for {response_model.__name__}: {exc}"
            ) from exc
