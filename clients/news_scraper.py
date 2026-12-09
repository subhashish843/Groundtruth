"""Free-tier news scraper using requests + BeautifulSoup with URL, timestamp, and SHA-256 provenance."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import requests
from bs4 import BeautifulSoup

DEFAULT_SCRAPER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


@dataclass(frozen=True)
class ScrapedArticle:
    """Raw scraped HTML artifact with provenance metadata."""

    source_url: str
    retrieval_time: datetime
    source_hash: str
    headline: str
    raw_html_bytes: bytes

    def to_extract_payload(self, *, claim_tag: str | None = None) -> dict[str, Any]:
        """Convert to POST /extract request JSON for trafilatura extraction inside ingestor."""
        return {
            "source_type": "news_html",
            "source_url": self.source_url,
            "retrieval_time": self.retrieval_time.isoformat(),
            "claim_tag": claim_tag,
            "content_base64": base64.b64encode(self.raw_html_bytes).decode("ascii"),
        }

    def to_verification_queue_payload(self, *, official_source_matched: bool = False) -> dict[str, Any]:
        """Convert to verification_queue event payload."""
        return {
            "raw_headline": self.headline,
            "source_url": self.source_url,
            "source_hash": self.source_hash,
            "check_status": "pending",
            "official_source_matched": official_source_matched,
        }


class NewsScraper:
    """Scrapes raw news HTML via requests + BeautifulSoup and stores URL + timestamp + SHA-256."""

    def __init__(self, timeout: int = 20) -> None:
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(DEFAULT_SCRAPER_HEADERS)

    @staticmethod
    def parse_headline(raw_html_bytes: bytes, fallback_url: str) -> str:
        """Extract best-effort article headline using BeautifulSoup."""
        html_str = raw_html_bytes.decode("utf-8", errors="replace")
        soup = BeautifulSoup(html_str, "html.parser")
        og_title = soup.find("meta", attrs={"property": "og:title"})
        if og_title and og_title.get("content"):
            return " ".join(str(og_title["content"]).split())
        h1 = soup.find("h1")
        if h1 and h1.get_text(strip=True):
            return " ".join(h1.get_text(" ", strip=True).split())
        if soup.title and soup.title.get_text(strip=True):
            return " ".join(soup.title.get_text(" ", strip=True).split())
        return fallback_url

    def fetch(self, url: str) -> ScrapedArticle:
        """Download news HTML page and compute SHA-256 hash + UTC retrieval timestamp."""
        resp = self._session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        raw_bytes = resp.content
        retrieval_time = datetime.now(timezone.utc)
        source_hash = hashlib.sha256(raw_bytes).hexdigest()
        headline = self.parse_headline(raw_bytes, fallback_url=url)

        return ScrapedArticle(
            source_url=resp.url or url,
            retrieval_time=retrieval_time,
            source_hash=source_hash,
            headline=headline,
            raw_html_bytes=raw_bytes,
        )

    def fetch_and_ingest(
        self,
        url: str,
        ingestor_url: str,
        *,
        claim_tag: str | None = None,
        queue_verification: bool = True,
    ) -> dict[str, Any]:
        """Scrape URL, send HTML to isolated ingestor POST /extract, and optionally queue headline."""
        article = self.fetch(url)
        extract_resp = requests.post(
            f"{ingestor_url.rstrip('/')}/extract",
            json=article.to_extract_payload(claim_tag=claim_tag),
            timeout=self.timeout,
        )
        extract_resp.raise_for_status()
        result: dict[str, Any] = {
            "article": {
                "source_url": article.source_url,
                "retrieval_time": article.retrieval_time.isoformat(),
                "source_hash": article.source_hash,
                "headline": article.headline,
            },
            "extract": extract_resp.json(),
        }

        if queue_verification:
            vq_resp = requests.post(
                f"{ingestor_url.rstrip('/')}/verification-queue",
                json=article.to_verification_queue_payload(),
                timeout=self.timeout,
            )
            vq_resp.raise_for_status()
            result["verification_queue"] = vq_resp.json()

        return result
