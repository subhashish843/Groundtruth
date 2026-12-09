"""Tests for PDF, HTML, and NSE/yfinance JSON extractors, SHA-256 hashing, and locators."""

from __future__ import annotations

import hashlib
import json
import unittest
from unittest.mock import MagicMock, patch

from ingestor import extractors
from ingestor.extractors import (
    compute_sha256,
    extract_document,
    extract_news_html,
    extract_pdf,
    extract_structured_json,
)


class TestExtractors(unittest.TestCase):
    def test_structured_nse_json_extraction_and_hash(self) -> None:
        payload = {
            "symbol": "RELIANCE",
            "announcements": [
                {"desc": "Board Meeting Intimation for Q3 Results", "dt": "2026-12-09"},
                {"desc": "Press Release on Jio ARPU", "dt": "2026-12-08"},
            ],
        }
        raw = json.dumps(payload).encode("utf-8")
        res = extract_structured_json(raw, "https://www.nseindia.com/api/corporate-announcements", source_type="nse_json")
        self.assertEqual(res.source_hash, hashlib.sha256(raw).hexdigest())
        self.assertEqual(len(res.passages), 3)
        self.assertEqual(res.passages[0].page_or_para, "section:announcements,para:1")
        self.assertEqual(res.passages[1].page_or_para, "section:announcements,para:2")
        self.assertEqual(res.passages[2].page_or_para, "section:symbol,para:1")

    def test_html_extraction_with_trafilatura_or_bs4_fallback(self) -> None:
        html = (
            b"<html><head><title>Reliance Update</title></head>"
            b"<body><article><h1>Reliance Reports Capex</h1>"
            b"<p>Reliance Industries announced expansion in jamnagar green energy.</p>"
            b"<p>Debt to EBITDA remained conservative at 0.8x.</p>"
            b"</article></body></html>"
        )
        # Ensure test passes even in environments without trafilatura/bs4 installed by mocking trafilatura if absent
        if extractors.trafilatura is None and extractors.BeautifulSoup is None:
            fake_trafilatura = MagicMock()
            fake_trafilatura.extract.side_effect = [
                "<doc><main><head>Reliance Reports Capex</head><p>Reliance Industries announced expansion.</p></main></doc>",
            ]
            with patch.object(extractors, "trafilatura", fake_trafilatura):
                res = extract_news_html(html, "https://example.com/reliance")
        else:
            res = extract_news_html(html, "https://example.com/reliance")

        self.assertEqual(res.source_hash, compute_sha256(html))
        self.assertGreaterEqual(len(res.passages), 1)
        self.assertTrue(res.passages[0].page_or_para.startswith("para:"))

    def test_pdf_extraction_locators_with_pymupdf_or_mock(self) -> None:
        raw_pdf = b"%PDF-1.4\n%fake-pdf-bytes\n"
        if extractors.fitz is None and extractors.pdfplumber is None:
            fake_page_1 = MagicMock()
            fake_page_1.get_text.return_value = [
                (10.0, 20.0, 200.0, 40.0, "Clause 30 Disclosure: Board Approval.", 0, 0),
                (10.0, 50.0, 200.0, 80.0, "Capital expenditure guidance unchanged.", 1, 0),
            ]
            fake_page_2 = MagicMock()
            fake_page_2.get_text.return_value = [
                (10.0, 20.0, 200.0, 40.0, "Consolidated net profit grew 9%.", 0, 0),
            ]
            fake_doc = MagicMock()
            fake_doc.__len__.return_value = 2
            fake_doc.__getitem__.side_effect = [fake_page_1, fake_page_2]
            fake_fitz = MagicMock()
            fake_fitz.open.return_value = fake_doc
            with patch.object(extractors, "fitz", fake_fitz):
                res = extract_pdf(raw_pdf, "https://nsearchives.nseindia.com/corporate/RELIANCE_filing.pdf")
        else:
            # Generate a real 2-page PDF in memory via PyMuPDF if installed
            doc = extractors.fitz.open()
            p1 = doc.new_page()
            p1.insert_text((72, 72), "Clause 30 Disclosure: Board Approval.\n\nCapital expenditure guidance unchanged.")
            p2 = doc.new_page()
            p2.insert_text((72, 72), "Consolidated net profit grew 9%.")
            raw_pdf = doc.tobytes()
            doc.close()
            res = extract_pdf(raw_pdf, "https://nsearchives.nseindia.com/corporate/RELIANCE_filing.pdf")

        self.assertEqual(res.source_hash, hashlib.sha256(raw_pdf).hexdigest())
        locators = [p.page_or_para for p in res.passages]
        self.assertIn("page:1,para:1", locators)
        self.assertIn("page:2,para:1", locators)

    def test_extract_document_rejects_unknown_type(self) -> None:
        with self.assertRaises(extractors.ExtractionError):
            extract_document(b"hello", source_type="executable_binary", source_url="https://example.com")


if __name__ == "__main__":
    unittest.main()
