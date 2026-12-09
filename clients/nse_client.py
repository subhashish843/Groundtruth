"""Free-tier NSE India client using nsetools/nsepy with public NSE JSON session fallback."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import requests

from clients.yfinance_client import SourceDocument

try:
    from nsetools import Nse  # type: ignore
except ImportError:  # pragma: no cover
    Nse = None  # type: ignore

try:
    from nsepy import get_history as nsepy_get_history  # type: ignore
except ImportError:  # pragma: no cover
    nsepy_get_history = None  # type: ignore

NSE_BASE_URL = "https://www.nseindia.com"

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}


class NSEClient:
    """Free-tier NSE quote, index, and corporate announcement/filing client."""

    def __init__(self, timeout: int = 20) -> None:
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(NSE_HEADERS)
        self._cookies_warmed = False

    def _warm_cookies(self) -> None:
        if self._cookies_warmed:
            return
        resp = self._session.get(NSE_BASE_URL, timeout=self.timeout)
        resp.raise_for_status()
        self._cookies_warmed = True

    def _get_nse_json(self, path_and_query: str) -> tuple[str, Any]:
        self._warm_cookies()
        url = f"{NSE_BASE_URL}{path_and_query}"
        resp = self._session.get(url, timeout=self.timeout)
        if resp.status_code in (401, 403):
            # Refresh NSE session cookies once on expiry
            self._cookies_warmed = False
            self._warm_cookies()
            resp = self._session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return url, resp.json()

    @staticmethod
    def _wrap_json(source_url: str, payload: Any) -> SourceDocument:
        retrieval_time = datetime.now(timezone.utc)
        raw_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        return SourceDocument(
            source_type="nse_json",
            source_url=source_url,
            source_hash=hashlib.sha256(raw_bytes).hexdigest(),
            retrieval_time=retrieval_time,
            raw_bytes=raw_bytes,
            payload=payload,
        )

    def get_index_quote(self, index_name: str = "NIFTY 50") -> SourceDocument:
        """Fetch live NSE index quote via nsetools or NSE public API."""
        if Nse is not None:
            try:
                nse = Nse()
                quote_data = nse.get_index_quote(index_name)
                if quote_data:
                    return self._wrap_json(
                        f"{NSE_BASE_URL}/api/equity-stockIndices?index={quote(index_name)}",
                        {"source": "nsetools", "index": index_name, "data": quote_data},
                    )
            except Exception:
                pass

        url, data = self._get_nse_json(f"/api/equity-stockIndices?index={quote(index_name)}")
        return self._wrap_json(url, {"source": "nse_api", "index": index_name, "data": data})

    def get_equity_quote(self, symbol: str = "RELIANCE") -> SourceDocument:
        """Fetch live equity quote via nsetools, NSEpy, or NSE public API."""
        clean_symbol = symbol.strip().upper().removesuffix(".NS")
        if Nse is not None:
            try:
                nse = Nse()
                quote_data = nse.get_quote(clean_symbol)
                if quote_data:
                    return self._wrap_json(
                        f"{NSE_BASE_URL}/api/quote-equity?symbol={quote(clean_symbol)}",
                        {"source": "nsetools", "symbol": clean_symbol, "data": quote_data},
                    )
            except Exception:
                pass

        try:
            url, data = self._get_nse_json(f"/api/quote-equity?symbol={quote(clean_symbol)}")
            return self._wrap_json(url, {"source": "nse_api", "symbol": clean_symbol, "data": data})
        except Exception:
            if nsepy_get_history is not None:
                end_dt = date.today()
                start_dt = end_dt - timedelta(days=7)
                df = nsepy_get_history(symbol=clean_symbol, start=start_dt, end=end_dt)
                records = df.reset_index().to_dict(orient="records") if df is not None and not df.empty else []
                return self._wrap_json(
                    f"{NSE_BASE_URL}/api/quote-equity?symbol={quote(clean_symbol)}",
                    {"source": "nsepy", "symbol": clean_symbol, "history": records},
                )
            raise

    def get_corporate_announcements(
        self,
        symbol: str = "RELIANCE",
        *,
        index: str = "equities",
    ) -> SourceDocument:
        """Fetch recent official corporate filings/announcements for an NSE symbol."""
        clean_symbol = symbol.strip().upper().removesuffix(".NS")
        url, data = self._get_nse_json(
            f"/api/corporate-announcements?index={quote(index)}&symbol={quote(clean_symbol)}"
        )
        return self._wrap_json(
            url,
            {"source": "nse_corporate_announcements", "symbol": clean_symbol, "announcements": data},
        )

    def download_filing_pdf(self, pdf_url: str) -> SourceDocument:
        """Download an official NSE filing PDF and compute its SHA-256 hash."""
        self._warm_cookies()
        resp = self._session.get(pdf_url, timeout=self.timeout)
        resp.raise_for_status()
        raw_bytes = resp.content
        if not raw_bytes.startswith(b"%PDF"):
            raise ValueError(f"Expected PDF bytes from {pdf_url}, received content-type {resp.headers.get('Content-Type')}")

        return SourceDocument(
            source_type="pdf_filing",
            source_url=pdf_url,
            source_hash=hashlib.sha256(raw_bytes).hexdigest(),
            retrieval_time=datetime.now(timezone.utc),
            raw_bytes=raw_bytes,
            payload={"size_bytes": len(raw_bytes)},
        )

    def ingest_document(
        self,
        ingestor_url: str,
        doc: SourceDocument,
        *,
        claim_tag: str | None = None,
    ) -> dict[str, Any]:
        """Submit any fetched NSE SourceDocument to the isolated ingestor POST /extract."""
        resp = requests.post(
            f"{ingestor_url.rstrip('/')}/extract",
            json=doc.to_ingestor_json(claim_tag=claim_tag),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()
