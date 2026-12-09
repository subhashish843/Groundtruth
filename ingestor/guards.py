"""Hard paper-only and read-only broker guards for portfolio and ingestion endpoints."""

from __future__ import annotations

import os
import re
from typing import Any, Mapping
from urllib.parse import urlparse


class PaperOnlyViolation(PermissionError):
    """Raised when a write to portfolio_state is not strictly simulated=True."""


class BrokerKeyViolation(PermissionError):
    """Raised when real broker API keys or live order-placement endpoints are detected."""


FORBIDDEN_BROKER_ENV_VARS: tuple[str, ...] = (
    "UPSTOX_API_KEY",
    "UPSTOX_API_SECRET",
    "UPSTOX_ACCESS_TOKEN",
    "ZERODHA_API_KEY",
    "ZERODHA_API_SECRET",
    "KITE_API_KEY",
    "KITE_ACCESS_TOKEN",
    "ANGEL_API_KEY",
    "ANGEL_CLIENT_ID",
    "DHAN_ACCESS_TOKEN",
    "DHAN_CLIENT_ID",
    "FYERS_ACCESS_TOKEN",
    "ICICI_BREEZE_API_KEY",
)

FORBIDDEN_BROKER_KEY_NAMES: tuple[str, ...] = (
    "upstox_api_key",
    "upstox_api_secret",
    "upstox_access_token",
    "zerodha_api_key",
    "kite_api_key",
    "kite_access_token",
    "angel_api_key",
    "dhan_access_token",
    "fyers_access_token",
    "broker_api_key",
    "broker_access_token",
    "x-api-key",
    "api-key",
)

BROKER_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}", re.IGNORECASE),
    re.compile(r"/v\d+/order/(?:place|modify|cancel)", re.IGNORECASE),
    re.compile(r"api\.upstox\.com/v\d+/order", re.IGNORECASE),
    re.compile(r"api-hft\.upstox\.com", re.IGNORECASE),
    re.compile(r"kite\.zerodha\.com/orders", re.IGNORECASE),
    re.compile(
        r"(?:upstox_api_key|upstox_access_token|kite_api_key|zerodha_api_key|dhan_access_token|angel_api_key)\s*[:=]\s*['\"]?[A-Za-z0-9._-]{8,}",
        re.IGNORECASE,
    ),
)

# Strictly allow-listed read-only Upstox market data path prefixes.
READ_ONLY_UPSTOX_PATH_PREFIXES: tuple[str, ...] = (
    "/v2/market-quote/quotes",
    "/v2/market-quote/ohlc",
    "/v2/market-quote/ltp",
    "/v2/historical-candle/",
    "/v2/option/chain",
    "/v2/market/holidays",
    "/v2/market/timings",
)

FORBIDDEN_UPSTOX_PATH_KEYWORDS: tuple[str, ...] = (
    "/order",
    "/orders",
    "/trade",
    "/gtt",
    "/charges/brokerage",
    "/portfolio/convert-position",
)


def _iter_kv_strings(obj: Any, prefix: str = "") -> list[tuple[str, str, bool]]:
    """Flatten nested mappings/lists into (path_key, string_value, is_key_name) tuples."""
    items: list[tuple[str, str, bool]] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            key_str = f"{prefix}.{k}" if prefix else str(k)
            items.append((key_str, str(k), True))
            items.extend(_iter_kv_strings(v, key_str))
    elif isinstance(obj, (list, tuple)):
        for idx, v in enumerate(obj):
            items.extend(_iter_kv_strings(v, f"{prefix}[{idx}]"))
    elif obj is not None:
        items.append((prefix, str(obj), False))
    return items


def scan_for_broker_keys(
    *,
    payload: Any = None,
    headers: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    check_env: bool = True,
) -> list[str]:
    """Scan payload, HTTP headers, and environment for real broker API keys or order endpoints.

    Returns human-readable violation descriptions (never echoing raw secret values).
    """
    violations: list[str] = []

    if check_env:
        active_env = os.environ if env is None else env
        for var in FORBIDDEN_BROKER_ENV_VARS:
            val = active_env.get(var, "")
            if val and val.strip():
                violations.append(f"forbidden environment credential detected: {var}")

    if headers:
        for h_name, h_val in headers.items():
            lowered = h_name.lower()
            if lowered in {"authorization", "x-api-key", "api-key", "x-upstox-api-key"} and h_val:
                if lowered == "authorization" and h_val.strip().lower().startswith("bearer "):
                    violations.append(f"forbidden broker auth header: {h_name}")
                elif lowered != "authorization":
                    violations.append(f"forbidden broker API key header: {h_name}")
            for pat in BROKER_VALUE_PATTERNS:
                if h_val and pat.search(h_val):
                    violations.append(f"forbidden broker pattern in header {h_name}")

    if payload is not None:
        for key_path, text_val, is_key_name in _iter_kv_strings(payload):
            leaf_key = key_path.split(".")[-1].split("[")[0].lower()
            if not is_key_name and leaf_key in FORBIDDEN_BROKER_KEY_NAMES and text_val.strip():
                violations.append(f"forbidden broker key field in payload: {key_path}")
            for pat in BROKER_VALUE_PATTERNS:
                if pat.search(text_val):
                    violations.append(f"forbidden broker credential/order URL pattern in payload at {key_path or 'root'}")

    # Deduplicate while preserving deterministic order
    return list(dict.fromkeys(violations))


def assert_no_broker_keys(
    *,
    payload: Any = None,
    headers: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    check_env: bool = True,
) -> None:
    """Raise BrokerKeyViolation if any real broker API key or order endpoint is detected."""
    violations = scan_for_broker_keys(
        payload=payload,
        headers=headers,
        env=env,
        check_env=check_env,
    )
    if violations:
        raise BrokerKeyViolation(
            "Rejected call due to real broker credentials or live order endpoints: "
            + "; ".join(violations)
        )


def assert_paper_only_portfolio_write(
    record: Mapping[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    check_env: bool = True,
) -> dict[str, Any]:
    """Validate that a write to portfolio_state is strictly simulated=True with no broker keys."""
    if record.get("simulated") is not True:
        raise PaperOnlyViolation(
            "Hard constraint violation: every write to portfolio_state must specify simulated=True"
        )

    broker_mode = record.get("broker_mode", "PAPER_ONLY")
    if broker_mode != "PAPER_ONLY":
        raise PaperOnlyViolation(
            f"Hard constraint violation: broker_mode must be 'PAPER_ONLY', got {broker_mode!r}"
        )

    assert_no_broker_keys(payload=record, headers=headers, env=env, check_env=check_env)

    normalized = dict(record)
    normalized["simulated"] = True
    normalized["broker_mode"] = "PAPER_ONLY"
    return normalized


def assert_upstox_read_only(method: str, url_or_path: str) -> str:
    """Enforce that any Upstox call is strictly a read-only GET on market-data endpoints."""
    normalized_method = method.strip().upper()
    if normalized_method != "GET":
        raise BrokerKeyViolation(
            f"Upstox access is strictly READ-ONLY (GET only). Blocked method: {normalized_method}"
        )

    parsed = urlparse(url_or_path)
    path = parsed.path if parsed.scheme else url_or_path
    path_lower = path.lower()

    for forbidden in FORBIDDEN_UPSTOX_PATH_KEYWORDS:
        if forbidden in path_lower:
            raise BrokerKeyViolation(
                f"Upstox order/trade endpoint is strictly forbidden (READ-ONLY mode): {path}"
            )

    if not any(path_lower.startswith(prefix) for prefix in READ_ONLY_UPSTOX_PATH_PREFIXES):
        raise BrokerKeyViolation(
            f"Upstox path is not in the READ-ONLY market-data allowlist: {path}"
        )

    return path
