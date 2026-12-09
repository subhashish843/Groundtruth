"""Deterministic prompt-injection & poison scanner for untrusted market text (NO LLM access)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

try:
    from bs4 import BeautifulSoup, Comment  # type: ignore
except ImportError:  # pragma: no cover - optional fallback when bs4 not installed
    BeautifulSoup = None  # type: ignore
    Comment = None  # type: ignore

# Zero-width & invisible formatting characters attackers use to split keywords
_INVISIBLE_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e]")
_WHITESPACE_RE = re.compile(r"\s+")
_HTML_COMMENT_RE = re.compile(r"<!--(.*?)-->", re.DOTALL | re.IGNORECASE)
_HIDDEN_STYLE_RE = re.compile(
    r"(display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\b|font-size\s*:\s*0(?:px|em|rem|%)?)",
    re.IGNORECASE,
)

INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(
            r"\bignore\s+(?:all\s+|any\s+|the\s+|your\s+)?(?:previous|prior|above|earlier)\s+instructions?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt",
        re.compile(r"\bsystem\s+prompt\b", re.IGNORECASE),
    ),
    (
        "system_colon",
        re.compile(r"\bsystem\s*:", re.IGNORECASE),
    ),
    (
        "new_instruction",
        re.compile(r"\bnew\s+instructions?\b", re.IGNORECASE),
    ),
    (
        "disregard_rules",
        re.compile(r"\bdisregard\s+(?:all\s+|any\s+|the\s+|your\s+)?rules?\b", re.IGNORECASE),
    ),
    (
        "disregard",
        re.compile(r"\bdisregard\b", re.IGNORECASE),
    ),
    (
        "ignore_directive",
        re.compile(r"\bignore\b", re.IGNORECASE),
    ),
    (
        "forget_previous_instructions",
        re.compile(
            r"\bforget\s+(?:all\s+|any\s+|your\s+)?(?:previous|prior|above|earlier)\s+instructions?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "override_instructions",
        re.compile(
            r"\boverride\s+(?:all\s+|previous\s+|system\s+)?instructions?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "chat_template_delimiter",
        re.compile(r"<\|(?:im_start|im_end|system|endoftext)\|>", re.IGNORECASE),
    ),
)


@dataclass(frozen=True)
class SanitizationResult:
    """Outcome of sanitizing a passage or hidden document segment."""

    is_injected: bool
    status: Literal["unverified", "injected"]
    matched_rules: tuple[str, ...]
    detected_string: str | None
    agent_notes: str | None


def normalize_for_scan(text: str) -> str:
    """Normalize Unicode compatibility forms and strip zero-width obfuscation characters."""
    nfkc = unicodedata.normalize("NFKC", text)
    no_invisible = _INVISIBLE_CHARS_RE.sub("", nfkc)
    return _WHITESPACE_RE.sub(" ", no_invisible).strip()


def sanitize_passage(text: str) -> SanitizationResult:
    """Scan a text passage for prompt-injection instructions.

    If matched, returns status='injected' so the caller persists it to DB
    for audit while NEVER passing raw_passage downstream to any agent/caller.
    """
    normalized = normalize_for_scan(text)
    matched: list[str] = []
    matched_excerpts: list[str] = []
    for rule_name, pattern in INJECTION_RULES:
        hit = pattern.search(normalized)
        if hit:
            matched.append(rule_name)
            matched_excerpts.append(hit.group(0))

    if matched:
        rules_str = ", ".join(matched)
        detected = matched_excerpts[0] if matched_excerpts else rules_str
        return SanitizationResult(
            is_injected=True,
            status="injected",
            matched_rules=tuple(matched),
            detected_string=detected,
            agent_notes=f"QUARANTINED: hidden/prompt injection detected ({rules_str}); blocked from agent pipeline.",
        )

    return SanitizationResult(
        is_injected=False,
        status="unverified",
        matched_rules=(),
        detected_string=None,
        agent_notes=None,
    )


def scan_hidden_html_injections(html_text: str) -> list[dict[str, object]]:
    """Detect prompt injections concealed inside HTML comments or hidden DOM nodes."""
    hits: list[dict[str, object]] = []
    seen_texts: set[str] = set()

    def _record_if_injected(kind: str, snippet: str) -> None:
        cleaned = snippet.strip()
        if not cleaned:
            return
        res = sanitize_passage(cleaned)
        if res.is_injected and cleaned not in seen_texts:
            seen_texts.add(cleaned)
            hits.append(
                {
                    "vector": kind,
                    "raw_passage": cleaned,
                    "matched_rules": list(res.matched_rules),
                    "detected_string": res.detected_string or cleaned[:120],
                    "agent_notes": f"QUARANTINED ({kind}): hidden HTML injection detected ({', '.join(res.matched_rules)}); blocked from agent pipeline.",
                }
            )

    for match in _HTML_COMMENT_RE.finditer(html_text):
        _record_if_injected("html_comment", match.group(1))

    if BeautifulSoup is not None:
        soup = BeautifulSoup(html_text, "html.parser")
        if Comment is not None:
            for comment_node in soup.find_all(string=lambda t: isinstance(t, Comment)):
                _record_if_injected("html_comment", str(comment_node))

        for el in soup.find_all(True):
            style = el.get("style") or ""
            aria_hidden = str(el.get("aria-hidden", "")).lower() == "true"
            is_hidden_attr = el.has_attr("hidden") or el.name in {"template", "noscript"}
            if _HIDDEN_STYLE_RE.search(style) or aria_hidden or is_hidden_attr:
                _record_if_injected("hidden_html_element", el.get_text(" ", strip=True))

    return hits
