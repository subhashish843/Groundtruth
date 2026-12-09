"""Free-tier yfinance client for NSE tickers (default: RELIANCE.NS)."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import requests

try:
    import yfinance as yf
except ImportError:  # pragma: no cover
    yf = None  # type: ignore


@dataclass(frozen=True)
class SourceDocument:
    """Fetched raw source payload with provenance metadata and SHA-256 hash."""

    source_type: str
    source_url: str
    source_hash: str
    retrieval_time: datetime
    raw_bytes: bytes
    payload: Any

    def to_ingestor_json(self, *, claim_tag: str | None = None) -> dict[str, Any]:
        """Serialize into POST /extract JSON payload format."""
        return {
            "source_type": self.source_type,
            "source_url": self.source_url,
            "retrieval_time": self.retrieval_time.isoformat(),
            "claim_tag": claim_tag,
            "content_base64": base64.b64encode(self.raw_bytes).decode("ascii"),
        }


class YFinanceClient:
    """Fetches free-tier quotes and OHLCV history via yfinance."""

    def fetch_quote_and_history(
        self,
        ticker: str = "RELIANCE.NS",
        *,
        period: str = "1mo",
        interval: str = "1d",
    ) -> SourceDocument:
        """Fetch quote snapshot and OHLCV history for an Indian/global ticker."""
        if yf is None:
            raise RuntimeError("yfinance package is not installed")

        t = yf.Ticker(ticker)
        retrieval_time = datetime.now(timezone.utc)

        fast_info_dict: dict[str, Any] = {}
        try:
            fi = t.fast_info
            for key in (
                "last_price",
                "previous_close",
                "open",
                "day_high",
                "day_low",
                "year_high",
                "year_low",
                "market_cap",
                "currency",
                "exchange",
                "last_volume",
            ):
                val = fi.get(key) if hasattr(fi, "get") else getattr(fi, key, None)
                if val is not None:
                    fast_info_dict[key] = val
        except Exception:
            fast_info_dict = {}

        history_records: list[dict[str, Any]] = []
        hist_df = t.history(period=period, interval=interval)
        if hist_df is not None and not hist_df.empty:
            reset_df = hist_df.reset_index()
            for row in reset_df.to_dict(orient="records"):
                clean_row = {
                    str(k): (v.isoformat() if hasattr(v, "isoformat") else v)
                    for k, v in row.items()
                }
                history_records.append(clean_row)

        payload = {
            "ticker": ticker,
            "period": period,
            "interval": interval,
            "retrieval_time": retrieval_time.isoformat(),
            "quote": fast_info_dict,
            "history": history_records,
        }
        raw_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        source_hash = hashlib.sha256(raw_bytes).hexdigest()

        return SourceDocument(
            source_type="yfinance_json",
            source_url=f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range={period}&interval={interval}",
            source_hash=source_hash,
            retrieval_time=retrieval_time,
            raw_bytes=raw_bytes,
            payload=payload,
        )

    def ingest(
        self,
        ingestor_url: str,
        ticker: str = "RELIANCE.NS",
        *,
        period: str = "1mo",
        interval: str = "1d",
        claim_tag: str | None = None,
        timeout: int = 20,
    ) -> dict[str, Any]:
        """Fetch from yfinance and submit directly to the isolated ingestor POST /extract."""
        doc = self.fetch_quote_and_history(ticker=ticker, period=period, interval=interval)
        resp = requests.post(
            f"{ingestor_url.rstrip('/')}/extract",
            json=doc.to_ingestor_json(claim_tag=claim_tag or f"yfinance:{ticker}"),
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()
