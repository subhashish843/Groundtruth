"""Explicit READ-ONLY Upstox market-data guard client (order placement is strictly forbidden)."""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urljoin

import requests

from ingestor.guards import (
    BrokerKeyViolation,
    assert_paper_only_portfolio_write,
    assert_upstox_read_only,
)

UPSTOX_READ_ONLY_BASE_URL = "https://api.upstox.com"


class UpstoxReadOnlyClient:
    """Market-data-only Upstox adapter that hard-blocks order placement and live trading keys."""

    def __init__(self, base_url: str = UPSTOX_READ_ONLY_BASE_URL, timeout: int = 15) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def request_market_data(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Validate path is strictly a READ-ONLY market-data GET endpoint before calling."""
        clean_path = assert_upstox_read_only(method, path)
        url = urljoin(f"{self.base_url}/", clean_path.lstrip("/"))
        resp = requests.get(
            url,
            params=dict(params or {}),
            headers=dict(headers or {"Accept": "application/json"}),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def place_order(self, *args: Any, **kwargs: Any) -> None:
        """Always blocked: live order placement is strictly forbidden in PAPER ONLY mode."""
        raise BrokerKeyViolation(
            "FORBIDDEN: Upstox order placement is permanently disabled (READ-ONLY / PAPER ONLY mode)."
        )

    @staticmethod
    def validate_paper_portfolio_write(
        position: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Validate portfolio_state write has simulated=True and contains zero real broker keys."""
        return assert_paper_only_portfolio_write(position, headers=headers, env=env)
