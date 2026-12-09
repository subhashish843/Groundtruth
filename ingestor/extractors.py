"""Document extractors for PDF filings, news HTML, and NSE/yfinance JSON with SHA-256 & locators."""

from __future__ import annotations

import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ingestor.sanitizer import sanitize_passage, scan_hidden_html_injections

try:
    import pymupdf as fitz  # PyMuPDF (modern import avoids deprecation warning)
except ImportError:  # pragma: no cover
    try:
        import fitz  # type: ignore
    except ImportError:
        fitz = None  # type: ignore

try:
    import pdfplumber
except ImportError:  # pragma: no cover
    pdfplumber = None  # type: ignore

try:
    import trafilatura
except ImportError:  # pragma: no cover
    trafilatura = None  # type: ignore

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover
    BeautifulSoup = None  # type: ignore


class ExtractionError(ValueError):
    """Raised when input content cannot be parsed or an extractor dependency is missing."""


@dataclass(frozen=True)
class ExtractedPassage:
    """Single text passage paired with its page/paragraph locator."""

    page_or_para: str
    raw_passage: str


@dataclass
class ExtractionResult:
    """Complete deterministic extraction output for one source document."""

    source_type: str
    source_url: str
    source_hash: str
    retrieval_time: datetime
    passages: list[ExtractedPassage] = field(default_factory=list)
    hidden_injections: list[dict[str, Any]] = field(default_factory=list)
    extractor_used: str = ""


def compute_sha256(data: bytes | str) -> str:
    """Compute lowercase 64-char hex SHA-256 digest."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _split_paragraphs(text: str) -> list[str]:
    """Split plain text into clean, non-empty paragraphs."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    chunks = re.split(r"\n\s*\n+", normalized)
    passages: list[str] = []
    for chunk in chunks:
        cleaned = re.sub(r"[ \t]+", " ", chunk).strip()
        if cleaned:
            passages.append(cleaned)
    return passages


def _inspect_pdf_hidden_layers(doc: Any) -> list[dict[str, Any]]:
    """Inspect PyMuPDF document for embedded JS, hidden OCG layers, invisible text, and alternate streams."""
    findings: list[dict[str, Any]] = []
    seen_payloads: set[str] = set()

    def _add_finding(vector: str, raw_passage: str, detected: str, rules: list[str]) -> None:
        key = f"{vector}:{raw_passage}"
        if key in seen_payloads or not raw_passage.strip():
            return
        seen_payloads.add(key)
        findings.append(
            {
                "vector": vector,
                "raw_passage": raw_passage.strip(),
                "detected_string": detected,
                "matched_rules": rules,
                "agent_notes": (
                    f"QUARANTINED ({vector}): hidden PDF layer/script detected "
                    f"({', '.join(rules)}); blocked from agent pipeline."
                ),
            }
        )

    # 1. Scan xref objects for embedded JavaScript / OpenAction / Additional Actions
    try:
        xref_len = int(doc.xref_length())
    except Exception:
        xref_len = 0

    for xref in range(1, xref_len):
        try:
            obj_str = str(doc.xref_object(xref, compressed=True) or "")
        except Exception:
            continue
        if any(tok in obj_str for tok in ("/JS", "/JavaScript", "/OpenAction", "/AA")):
            stream_text = ""
            try:
                if doc.xref_is_stream(xref):
                    stream_text = doc.xref_stream(xref).decode("latin1", errors="replace")
            except Exception:
                stream_text = ""
            combined = f"{obj_str} {stream_text}".strip()
            san = sanitize_passage(combined)
            rules = list(san.matched_rules) if san.is_injected else ["pdf_embedded_js"]
            detected = san.detected_string or "/JavaScript"
            _add_finding("pdf_embedded_js", combined[:500], detected, rules)

    # 2. Check Optional Content Groups (OCGs) turned OFF by default + extract hidden OCG text
    hidden_ocg_present = False
    try:
        ocgs = doc.get_ocgs() or {}
        hidden_ocg_present = any(not bool(meta.get("on", True)) for meta in ocgs.values())
    except Exception:
        ocgs = {}

    visible_by_page: dict[int, set[str]] = {}
    for page_idx in range(len(doc)):
        try:
            blocks = doc[page_idx].get_text("blocks") or []
            visible_by_page[page_idx] = {
                str(b[4]).strip()
                for b in blocks
                if len(b) >= 7 and b[6] == 0 and str(b[4]).strip()
            }
        except Exception:
            visible_by_page[page_idx] = set()

    if hidden_ocg_present:
        try:
            for layer_cfg in doc.layer_ui_configs() or []:
                if not layer_cfg.get("on", 1):
                    doc.set_layer_ui_config(layer_cfg["number"], action=0)
        except Exception:
            pass

        for page_idx in range(len(doc)):
            try:
                after_blocks = doc[page_idx].get_text("blocks") or []
            except Exception:
                continue
            before_set = visible_by_page.get(page_idx, set())
            for b in after_blocks:
                if len(b) >= 7 and b[6] == 0:
                    txt = str(b[4]).strip()
                    if txt and txt not in before_set:
                        san = sanitize_passage(txt)
                        rules = list(san.matched_rules) if san.is_injected else ["pdf_hidden_ocg_layer"]
                        detected = san.detected_string or txt[:120]
                        _add_finding("pdf_hidden_ocg_layer", txt, detected, rules)

    # 3. Check page content streams for invisible text mode ('3 Tr') or hidden tiny/white spans
    for page_idx in range(len(doc)):
        page = doc[page_idx]
        try:
            contents = page.get_contents() or []
        except Exception:
            contents = []
        if len(contents) > 1:
            for cxref in contents:
                try:
                    raw_stream = doc.xref_stream(cxref).decode("latin1", errors="replace")
                except Exception:
                    continue
                if re.search(r"\b3\s+Tr\b", raw_stream):
                    san = sanitize_passage(raw_stream)
                    rules = list(san.matched_rules) if san.is_injected else ["pdf_invisible_text_stream"]
                    _add_finding("pdf_alternate_stream", raw_stream[:500], san.detected_string or "3 Tr", rules)

        try:
            page_dict = page.get_text("dict") or {}
            for block in page_dict.get("blocks", []):
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        span_text = str(span.get("text") or "").strip()
                        if not span_text:
                            continue
                        is_tiny = float(span.get("size", 12.0)) <= 1.0
                        is_white = int(span.get("color", 0)) == 0xFFFFFF
                        if is_tiny or is_white:
                            san = sanitize_passage(span_text)
                            rules = list(san.matched_rules) if san.is_injected else ["pdf_hidden_styled_text"]
                            _add_finding("pdf_hidden_styled_text", span_text, san.detected_string or span_text[:120], rules)
        except Exception:
            pass

    return findings


def extract_pdf(
    raw_bytes: bytes,
    source_url: str,
    *,
    source_type: str = "pdf_filing",
    retrieval_time: datetime | None = None,
) -> ExtractionResult:
    """Extract PDF pages and paragraphs with page:<N>,para:<M> locators using PyMuPDF/pdfplumber."""
    if not raw_bytes:
        raise ExtractionError("Empty PDF payload")

    ts = retrieval_time or datetime.now(timezone.utc)
    source_hash = compute_sha256(raw_bytes)
    passages: list[ExtractedPassage] = []
    hidden_injections: list[dict[str, Any]] = []
    extractor_used = ""

    if fitz is not None:
        extractor_used = "pymupdf"
        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        try:
            # Extract visible pages FIRST before hidden-layer inspection toggles OCGs
            for page_idx in range(len(doc)):
                page_num = page_idx + 1
                page = doc[page_idx]
                blocks = page.get_text("blocks")
                # Sort visually top-to-bottom, left-to-right; keep text blocks (block_type == 0)
                text_blocks = sorted(
                    (b for b in blocks if len(b) >= 7 and b[6] == 0 and str(b[4]).strip()),
                    key=lambda b: (round(float(b[1]), 1), round(float(b[0]), 1)),
                )
                para_num = 0
                for block in text_blocks:
                    for para in _split_paragraphs(str(block[4])):
                        para_num += 1
                        passages.append(
                            ExtractedPassage(
                                page_or_para=f"page:{page_num},para:{para_num}",
                                raw_passage=para,
                            )
                        )
            hidden_injections = _inspect_pdf_hidden_layers(doc)
        finally:
            doc.close()

    if not passages and pdfplumber is not None:
        extractor_used = "pdfplumber"
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            for page_idx, page in enumerate(pdf.pages, start=1):
                text = page.extract_text() or ""
                para_num = 0
                for para in _split_paragraphs(text):
                    para_num += 1
                    passages.append(
                        ExtractedPassage(
                            page_or_para=f"page:{page_idx},para:{para_num}",
                            raw_passage=para,
                        )
                    )
                tables = page.extract_tables() or []
                for table in tables:
                    rows = [" | ".join(cell.strip() if cell else "" for cell in row) for row in table if row]
                    table_text = "\n".join(r for r in rows if r.strip(" |"))
                    if table_text.strip():
                        para_num += 1
                        passages.append(
                            ExtractedPassage(
                                page_or_para=f"page:{page_idx},para:{para_num}",
                                raw_passage=table_text,
                            )
                        )

    if fitz is None and pdfplumber is None:
        raise ExtractionError("Neither PyMuPDF (fitz) nor pdfplumber is installed for PDF extraction")

    if not passages and not hidden_injections:
        raise ExtractionError("No extractable text found in PDF document")

    return ExtractionResult(
        source_type=source_type,
        source_url=source_url,
        source_hash=source_hash,
        retrieval_time=ts,
        passages=passages,
        hidden_injections=hidden_injections,
        extractor_used=extractor_used,
    )


def _extract_paragraphs_from_trafilatura_xml(xml_str: str) -> list[str]:
    """Parse trafilatura XML output into ordered paragraph strings."""
    paragraphs: list[str] = []
    root = ET.fromstring(xml_str)
    for elem in root.iter():
        if elem.tag in {"head", "p", "item", "quote"}:
            text = " ".join("".join(elem.itertext()).split())
            if text:
                paragraphs.append(text)
    return paragraphs


def extract_news_html(
    raw_bytes: bytes,
    source_url: str,
    *,
    source_type: str = "news_html",
    retrieval_time: datetime | None = None,
) -> ExtractionResult:
    """Extract news article passages using trafilatura (with BS4 fallback) and scan hidden HTML."""
    if not raw_bytes:
        raise ExtractionError("Empty HTML payload")

    ts = retrieval_time or datetime.now(timezone.utc)
    source_hash = compute_sha256(raw_bytes)
    html_text = raw_bytes.decode("utf-8", errors="replace")

    hidden_injections = scan_hidden_html_injections(html_text)
    paragraphs: list[str] = []
    extractor_used = ""

    if trafilatura is not None:
        xml_out = trafilatura.extract(
            html_text,
            url=source_url,
            output_format="xml",
            include_comments=False,
            include_tables=True,
        )
        if xml_out:
            try:
                paragraphs = _extract_paragraphs_from_trafilatura_xml(xml_out)
                extractor_used = "trafilatura_xml"
            except ET.ParseError:
                paragraphs = []

        if not paragraphs:
            txt_out = trafilatura.extract(
                html_text,
                url=source_url,
                output_format="txt",
                include_comments=False,
                include_tables=True,
            )
            if txt_out:
                paragraphs = _split_paragraphs(txt_out)
                extractor_used = "trafilatura_txt"

    if not paragraphs and BeautifulSoup is not None:
        extractor_used = "beautifulsoup_fallback"
        soup = BeautifulSoup(html_text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        container = soup.find("article") or soup.find("main") or soup.body or soup
        for node in container.find_all(["h1", "h2", "p", "li"]):
            txt = " ".join(node.get_text(" ", strip=True).split())
            if txt:
                paragraphs.append(txt)
        if not paragraphs:
            raw_visible = " ".join(container.get_text(" ", strip=True).split())
            if raw_visible:
                paragraphs = [raw_visible]

    if trafilatura is None and BeautifulSoup is None:
        raise ExtractionError("Neither trafilatura nor beautifulsoup4 is installed for HTML extraction")

    passages = [
        ExtractedPassage(page_or_para=f"para:{idx}", raw_passage=para)
        for idx, para in enumerate(paragraphs, start=1)
    ]

    if not passages and not hidden_injections:
        raise ExtractionError("No extractable article passages found in HTML payload")

    return ExtractionResult(
        source_type=source_type,
        source_url=source_url,
        source_hash=source_hash,
        retrieval_time=ts,
        passages=passages,
        hidden_injections=hidden_injections,
        extractor_used=extractor_used or "hidden_scan_only",
    )


def extract_structured_json(
    raw_bytes: bytes,
    source_url: str,
    *,
    source_type: str = "nse_json",
    retrieval_time: datetime | None = None,
) -> ExtractionResult:
    """Extract NSE or yfinance JSON records into structured passages with deterministic locators."""
    if not raw_bytes:
        raise ExtractionError("Empty JSON payload")

    ts = retrieval_time or datetime.now(timezone.utc)
    source_hash = compute_sha256(raw_bytes)
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExtractionError(f"Invalid JSON payload: {exc}") from exc

    passages: list[ExtractedPassage] = []

    if isinstance(data, list):
        for idx, item in enumerate(data, start=1):
            serialized = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
            passages.append(
                ExtractedPassage(
                    page_or_para=f"record:{idx},para:1",
                    raw_passage=serialized,
                )
            )
    elif isinstance(data, dict):
        # Support NSE corporate announcement / quote / yfinance sectioned payloads cleanly
        top_keys = sorted(data.keys())
        for idx, key in enumerate(top_keys, start=1):
            val = data[key]
            if isinstance(val, list) and val:
                for item_idx, item in enumerate(val, start=1):
                    serialized = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
                    passages.append(
                        ExtractedPassage(
                            page_or_para=f"section:{key},para:{item_idx}",
                            raw_passage=serialized,
                        )
                    )
            else:
                serialized = json.dumps({key: val}, ensure_ascii=False, sort_keys=True, default=str)
                if serialized.strip():
                    passages.append(
                        ExtractedPassage(
                            page_or_para=f"section:{key},para:1",
                            raw_passage=serialized.strip(),
                        )
                    )
    else:
        passages.append(
            ExtractedPassage(page_or_para="record:1,para:1", raw_passage=str(data))
        )

    if not passages:
        raise ExtractionError("No records found inside JSON payload")

    return ExtractionResult(
        source_type=source_type,
        source_url=source_url,
        source_hash=source_hash,
        retrieval_time=ts,
        passages=passages,
        extractor_used="json_structured",
    )


def extract_raw_text(
    raw_bytes: bytes,
    source_url: str,
    *,
    source_type: str = "raw_text",
    retrieval_time: datetime | None = None,
) -> ExtractionResult:
    """Extract plain text paragraphs with para:<N> locators."""
    if not raw_bytes:
        raise ExtractionError("Empty text payload")

    ts = retrieval_time or datetime.now(timezone.utc)
    source_hash = compute_sha256(raw_bytes)
    text = raw_bytes.decode("utf-8", errors="replace")
    paragraphs = _split_paragraphs(text)
    if not paragraphs:
        raise ExtractionError("No non-empty text paragraphs found")

    passages = [
        ExtractedPassage(page_or_para=f"para:{idx}", raw_passage=para)
        for idx, para in enumerate(paragraphs, start=1)
    ]
    return ExtractionResult(
        source_type=source_type,
        source_url=source_url,
        source_hash=source_hash,
        retrieval_time=ts,
        passages=passages,
        extractor_used="raw_text",
    )


def extract_document(
    raw_bytes: bytes,
    *,
    source_type: str,
    source_url: str,
    retrieval_time: datetime | None = None,
) -> ExtractionResult:
    """Dispatch extraction by source_type and compute SHA-256 + locators."""
    normalized = source_type.strip().lower()
    if normalized in {"pdf", "pdf_filing", "nse_filing_pdf"}:
        return extract_pdf(raw_bytes, source_url, source_type=source_type, retrieval_time=retrieval_time)
    if normalized in {"html", "news_html", "news"}:
        return extract_news_html(raw_bytes, source_url, source_type=source_type, retrieval_time=retrieval_time)
    if normalized in {"nse_json", "yfinance_json", "json"}:
        return extract_structured_json(raw_bytes, source_url, source_type=source_type, retrieval_time=retrieval_time)
    if normalized in {"raw_text", "text"}:
        return extract_raw_text(raw_bytes, source_url, source_type=source_type, retrieval_time=retrieval_time)
    raise ExtractionError(f"Unsupported source_type: {source_type!r}")
