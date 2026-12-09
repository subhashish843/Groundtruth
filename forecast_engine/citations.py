"""Pure Python deterministic citation renderer (NO LLM access)."""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any, Literal, Mapping
from urllib.parse import urlparse

from agents.schemas import JudgeVerdict
from forecast_engine.repository import ForecastRepository

_DOMAIN_SOURCE_MAP: dict[str, str] = {
    "nseindia.com": "NSE India",
    "nsearchives.nseindia.com": "NSE India",
    "economictimes.indiatimes.com": "The Economic Times",
    "livemint.com": "Mint",
    "moneycontrol.com": "Moneycontrol",
    "business-standard.com": "Business Standard",
    "ril.com": "Reliance Industries",
    "finance.yahoo.com": "Yahoo Finance",
    "query1.finance.yahoo.com": "Yahoo Finance",
}


class BrokenCitationError(ValueError):
    """Raised when a cited card_id in judge_json is missing or quarantined."""


def _normalize_judge_dict(judge_json: Mapping[str, Any] | JudgeVerdict) -> dict[str, Any]:
    if isinstance(judge_json, JudgeVerdict):
        return judge_json.model_dump(mode="json")
    return dict(judge_json)


def _derive_source_name(source_url: str, source_type: str) -> str:
    parsed = urlparse(source_url)
    host = parsed.netloc.lower().removeprefix("www.")
    if host in _DOMAIN_SOURCE_MAP:
        return _DOMAIN_SOURCE_MAP[host]
    for suffix, label in _DOMAIN_SOURCE_MAP.items():
        if host.endswith(f".{suffix}"):
            return label
    if host:
        return host
    return source_type or "Unknown Source"


def _format_page_label(page_or_para: str) -> str:
    raw = page_or_para.strip()
    page_match = re.search(r"page:(\d+)", raw, re.IGNORECASE)
    para_match = re.search(r"para:(\d+)", raw, re.IGNORECASE)
    if page_match and para_match:
        return f"{page_match.group(1)}, para {para_match.group(1)}"
    if page_match:
        return page_match.group(1)
    if para_match and raw.lower().startswith("para:"):
        return f"para {para_match.group(1)}"
    return raw.replace(",", ", ")


def _format_retrieval_time(retrieval_time: Any) -> str:
    if isinstance(retrieval_time, datetime):
        return retrieval_time.isoformat()
    return str(retrieval_time)


def render_citations(
    judge_json: Mapping[str, Any] | JudgeVerdict,
    *,
    repo: ForecastRepository | None = None,
    database_url: str | None = None,
    output_format: Literal["markdown", "html"] = "markdown",
) -> str:
    """Render evidence footnotes for every card_id in judge_json['key_drivers'].

    Blocks output with BrokenCitationError('Broken citation: {card_id} missing.') if
    any card_id is missing from evidence_cards or has status='injected'.
    """
    payload = _normalize_judge_dict(judge_json)
    key_drivers = payload.get("key_drivers") or []

    ordered_card_ids: list[str] = []
    seen: set[str] = set()
    for driver in key_drivers:
        for cid in driver.get("cards") or []:
            cid_str = str(cid)
            if cid_str not in seen:
                seen.add(cid_str)
                ordered_card_ids.append(cid_str)

    if not ordered_card_ids:
        return "<ol class=\"citations\"></ol>" if output_format == "html" else "No citations referenced."

    active_repo = repo or ForecastRepository(database_url=database_url)
    cards_by_id = active_repo.fetch_evidence_cards_by_ids(ordered_card_ids)

    rendered_entries: list[str] = []
    for cid in ordered_card_ids:
        card = cards_by_id.get(cid)
        if card is None or card.get("status") == "injected":
            raise BrokenCitationError(f"Broken citation: {cid} missing.")

        source_name = _derive_source_name(
            str(card.get("source_url") or ""),
            str(card.get("source_type") or ""),
        )
        page_label = _format_page_label(str(card.get("page_or_para") or ""))
        time_str = _format_retrieval_time(card.get("retrieval_time"))
        clean_passage = re.sub(r"\s+", " ", str(card.get("raw_passage") or "")).strip()
        excerpt = clean_passage[:200]
        rendered_entries.append(
            f"[{source_name}] (p.{page_label}), retrieved {time_str}: '{excerpt}...'"
        )

    if output_format == "html":
        items = "".join(
            f"<li id=\"cite-{idx}\">{html.escape(entry, quote=False)}</li>"
            for idx, entry in enumerate(rendered_entries, start=1)
        )
        return f"<ol class=\"citations\">{items}</ol>"

    return "\n".join(
        f"[^{idx}]: {entry}"
        for idx, entry in enumerate(rendered_entries, start=1)
    )
