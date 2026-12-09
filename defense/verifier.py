"""Dual-source (Official Primary + >=2 Independent Secondary Outlets) Cross-Verification Protocol."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from defense.crisis import resolve_crisis
from defense.repository import DefenseRepository

logger = logging.getLogger(__name__)

OFFICIAL_PRIMARY_DOMAINS: tuple[str, ...] = (
    "rbi.org.in",
    "nseindia.com",
    "nsearchives.nseindia.com",
    "sebi.gov.in",
    "bseindia.com",
)

_STOPWORDS: set[str] = {
    "the", "and", "for", "with", "from", "that", "this", "into", "over",
    "amid", "after", "says", "said", "report", "reports", "breaking", "news",
    "urgent", "alert", "today", "market", "markets", "india", "indian",
}

UNVERIFIED_TIMEOUT_LOG = "Unverified shock detected — system did not react."


@dataclass(frozen=True)
class OfficialCircularEvidence:
    """Scraped or pre-fetched primary official circular payload."""

    url: str
    raw_bytes: bytes
    sha256_hash: str | None = None
    expected_hash: str | None = None


@dataclass(frozen=True)
class SecondaryNewsEvidence:
    """Secondary news outlet evidence item with independent domain and citation."""

    url: str
    headline: str
    passage: str
    sha256_hash: str | None = None
    citation_id: str | None = None


def _extract_keywords(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return {t for t in tokens if len(t) >= 3 and t not in _STOPWORDS}


def _normalized_host(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


def _is_official_domain(host: str) -> bool:
    return any(host == dom or host.endswith(f".{dom}") for dom in OFFICIAL_PRIMARY_DOMAINS)


def _extract_visible_text(raw_bytes: bytes) -> str:
    decoded = raw_bytes.decode("utf-8", errors="replace")
    soup = BeautifulSoup(decoded, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return " ".join(soup.get_text(" ", strip=True).split())


def _fact_matches(headline: str, candidate_text: str, *, fact_keywords: Sequence[str] | None = None) -> bool:
    keywords = {k.lower() for k in fact_keywords} if fact_keywords else _extract_keywords(headline)
    if not keywords:
        return False
    cand_tokens = set(re.findall(r"[a-z0-9]+", candidate_text.lower()))
    overlap = keywords & cand_tokens
    needed = min(2, len(keywords))
    return len(overlap) >= needed


class CrossVerifier:
    """Implements Source A (RBI/NSE official) + Source B (>=2 independent outlets) verification."""

    def __init__(
        self,
        repo: DefenseRepository | None = None,
        *,
        database_url: str | None = None,
        timeout: int = 15,
    ) -> None:
        self.repo = repo or DefenseRepository(database_url=database_url)
        self.timeout = timeout

    def verify_primary_official(
        self,
        event_headline: str,
        *,
        official_url: str | None = None,
        official_evidence: OfficialCircularEvidence | None = None,
        expected_hash: str | None = None,
        fact_keywords: Sequence[str] | None = None,
    ) -> tuple[bool, str | None, str]:
        """Source A: Scrape RBI/NSE official circular URL, verify SHA-256 hash and fact match."""
        target_url = official_evidence.url if official_evidence else (official_url or "")
        if not target_url:
            return False, None, "No official primary URL provided"

        host = _normalized_host(target_url)
        if not _is_official_domain(host):
            return False, None, f"Domain {host!r} is not an official RBI/NSE/SEBI/BSE domain"

        if official_evidence is not None:
            raw_bytes = official_evidence.raw_bytes
            expected = official_evidence.expected_hash or expected_hash
            claimed_hash = official_evidence.sha256_hash
        else:
            try:
                resp = requests.get(
                    target_url,
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                raw_bytes = resp.content
                expected = expected_hash
                claimed_hash = None
            except Exception as exc:
                return False, None, f"Failed to fetch official URL {target_url}: {exc}"

        actual_hash = hashlib.sha256(raw_bytes).hexdigest()
        if claimed_hash and claimed_hash != actual_hash:
            return False, actual_hash, "Official payload SHA-256 mismatch against claimed hash"
        if expected and expected != actual_hash:
            return False, actual_hash, "Official payload SHA-256 mismatch against expected hash"

        visible_text = _extract_visible_text(raw_bytes)
        if not _fact_matches(event_headline, visible_text, fact_keywords=fact_keywords):
            return False, actual_hash, "Official circular content did not match shock event headline"

        return True, actual_hash, f"Matched official primary source {host}"

    def verify_secondary_outlets(
        self,
        event_headline: str,
        secondary_sources: Sequence[SecondaryNewsEvidence | Mapping[str, Any] | str],
        *,
        fact_keywords: Sequence[str] | None = None,
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Source B: Require >= 2 independent news domains reporting same fact with citations."""
        matched_by_domain: dict[str, dict[str, Any]] = {}

        for item in secondary_sources:
            if isinstance(item, str):
                url = item
                try:
                    resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=self.timeout)
                    resp.raise_for_status()
                    raw_bytes = resp.content
                    sha = hashlib.sha256(raw_bytes).hexdigest()
                    text = _extract_visible_text(raw_bytes)
                    headline = text[:160]
                    citation_id = None
                except Exception:
                    continue
            elif isinstance(item, SecondaryNewsEvidence):
                url = item.url
                text = f"{item.headline} {item.passage}".strip()
                headline = item.headline
                sha = item.sha256_hash
                citation_id = item.citation_id
            else:
                url = str(item.get("url") or item.get("source_url") or "")
                headline = str(item.get("headline") or "")
                passage = str(item.get("passage") or item.get("raw_passage") or "")
                text = f"{headline} {passage}".strip()
                sha = item.get("sha256_hash") or item.get("source_hash")
                citation_id = item.get("citation_id") or item.get("card_id")

            if not url or not (sha or citation_id):
                continue

            host = _normalized_host(url)
            if not host or _is_official_domain(host):
                # Secondary outlets must be independent news outlets, not primary circulars
                continue

            if host in matched_by_domain:
                continue

            if _fact_matches(event_headline, text, fact_keywords=fact_keywords):
                matched_by_domain[host] = {
                    "domain": host,
                    "url": url,
                    "headline": headline,
                    "sha256_hash": sha,
                    "citation_id": citation_id,
                }

        matched_list = list(matched_by_domain.values())
        return len(matched_list) >= 2, matched_list

    def cross_verify(
        self,
        event_id: str,
        *,
        official_url: str | None = None,
        official_evidence: OfficialCircularEvidence | None = None,
        expected_official_hash: str | None = None,
        secondary_sources: Sequence[SecondaryNewsEvidence | Mapping[str, Any] | str] = (),
        fact_keywords: Sequence[str] | None = None,
        now: datetime | None = None,
        timeout_minutes: int = 5,
    ) -> dict[str, Any]:
        """Evaluate Source A and Source B for event_id and update verification_queue & crisis state."""
        event_row = self.repo.get_verification_event(event_id)
        if event_row is None:
            raise ValueError(f"verification_queue event_id={event_id!r} not found")

        headline = str(event_row["raw_headline"])
        official_matched, official_hash, official_note = self.verify_primary_official(
            headline,
            official_url=official_url,
            official_evidence=official_evidence,
            expected_hash=expected_official_hash,
            fact_keywords=fact_keywords,
        )
        secondary_matched, matched_secondary = self.verify_secondary_outlets(
            headline,
            secondary_sources,
            fact_keywords=fact_keywords,
        )

        # Confirmed ONLY when Source A AND Source B match
        if official_matched and secondary_matched:
            updated = self.repo.update_verification_event(
                event_id,
                check_status="confirmed",
                official_source_matched=True,
                source_hash=official_hash,
                secondary_sources=matched_secondary,
                resolution_notes=f"Confirmed by primary official ({official_note}) + {len(matched_secondary)} independent outlets.",
            )
            if self.repo.count_pending_verifications() == 0:
                resolve_crisis(resolution_note=f"Confirmed event {event_id}", repo=self.repo)
            return {
                "event_id": event_id,
                "check_status": "confirmed",
                "official_source_matched": True,
                "secondary_domain_count": len(matched_secondary),
                "event": updated,
            }

        # Check 5-minute unverified timeout
        created_at = event_row["created_at"]
        if isinstance(created_at, str):
            created_at = datetime.fromisoformat(created_at)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=timezone.utc)

        elapsed = current_time - created_at
        if elapsed >= timedelta(minutes=timeout_minutes):
            logger.warning(UNVERIFIED_TIMEOUT_LOG)
            updated = self.repo.update_verification_event(
                event_id,
                check_status="fake",
                official_source_matched=official_matched,
                source_hash=official_hash,
                secondary_sources=matched_secondary,
                resolution_notes=UNVERIFIED_TIMEOUT_LOG,
            )
            self.repo.insert_audit_log(
                event="unverified_shock_timeout",
                file_hash=official_hash or event_row.get("source_hash"),
                detected_string=headline[:200],
                action="marked_fake_no_reaction",
                details={
                    "event_id": event_id,
                    "official_matched": official_matched,
                    "secondary_domain_count": len(matched_secondary),
                    "elapsed_seconds": int(elapsed.total_seconds()),
                    "log_message": UNVERIFIED_TIMEOUT_LOG,
                },
            )
            return {
                "event_id": event_id,
                "check_status": "fake",
                "official_source_matched": official_matched,
                "secondary_domain_count": len(matched_secondary),
                "message": UNVERIFIED_TIMEOUT_LOG,
                "event": updated,
            }

        # Still pending within 5-minute window
        updated = self.repo.update_verification_event(
            event_id,
            check_status="pending",
            official_source_matched=official_matched,
            source_hash=official_hash,
            secondary_sources=matched_secondary,
            resolution_notes=official_note,
        )
        return {
            "event_id": event_id,
            "check_status": "pending",
            "official_source_matched": official_matched,
            "secondary_domain_count": len(matched_secondary),
            "event": updated,
        }
