"""Unit tests for free-tier yfinance, NSE, and news scraper clients."""

from __future__ import annotations

import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from clients import nse_client, yfinance_client
from clients.nse_client import NSEClient
from clients.yfinance_client import YFinanceClient

try:
    from clients import news_scraper
    from clients.news_scraper import NewsScraper
except ImportError:  # pragma: no cover - when bs4 is not yet installed locally
    news_scraper = None  # type: ignore
    NewsScraper = None  # type: ignore


class TestSourceClients(unittest.TestCase):
    def test_yfinance_client_hashes_reliance_payload(self) -> None:
        fake_df = MagicMock()
        fake_df.empty = False
        fake_df.reset_index.return_value.to_dict.return_value = [
            {"Date": "2026-12-08", "Close": 2950.5, "Volume": 1234567}
        ]
        fake_ticker = MagicMock()
        fake_ticker.fast_info = {"last_price": 2950.5, "currency": "INR", "exchange": "NSI"}
        fake_ticker.history.return_value = fake_df

        fake_yf = SimpleNamespace(Ticker=MagicMock(return_value=fake_ticker))
        with patch.object(yfinance_client, "yf", fake_yf):
            doc = YFinanceClient().fetch_quote_and_history("RELIANCE.NS", period="5d")

        self.assertEqual(doc.source_type, "yfinance_json")
        self.assertIn("RELIANCE.NS", doc.source_url)
        self.assertEqual(doc.source_hash, hashlib.sha256(doc.raw_bytes).hexdigest())
        self.assertEqual(doc.payload["quote"]["last_price"], 2950.5)

    def test_nse_client_corporate_announcements_fallback_session(self) -> None:
        client = NSEClient()
        mock_home_resp = MagicMock()
        mock_home_resp.raise_for_status.return_value = None

        mock_api_resp = MagicMock()
        mock_api_resp.status_code = 200
        mock_api_resp.raise_for_status.return_value = None
        mock_api_resp.json.return_value = [
            {"symbol": "RELIANCE", "desc": "Outcome of Board Meeting", "attchmntFile": "https://nsearchives.nseindia.com/corporate/sample.pdf"}
        ]

        with patch.object(nse_client, "Nse", None):
            with patch.object(client._session, "get", side_effect=[mock_home_resp, mock_api_resp]):
                doc = client.get_corporate_announcements("RELIANCE")

        self.assertEqual(doc.source_type, "nse_json")
        self.assertEqual(doc.source_hash, hashlib.sha256(doc.raw_bytes).hexdigest())
        self.assertEqual(doc.payload["symbol"], "RELIANCE")

    def test_news_scraper_stores_url_timestamp_and_hash(self) -> None:
        if NewsScraper is None:
            self.skipTest("beautifulsoup4 not installed in local sandbox interpreter")

        html_bytes = b"<html><head><title>NSE Filing News</title></head><body><h1>Reliance Q3 Update</h1></body></html>"
        scraper = NewsScraper()
        mock_resp = MagicMock()
        mock_resp.content = html_bytes
        mock_resp.url = "https://example.com/reliance-q3"
        mock_resp.raise_for_status.return_value = None

        with patch.object(scraper._session, "get", return_value=mock_resp):
            article = scraper.fetch("https://example.com/reliance-q3")

        self.assertEqual(article.source_url, "https://example.com/reliance-q3")
        self.assertEqual(article.source_hash, hashlib.sha256(html_bytes).hexdigest())
        self.assertEqual(article.headline, "Reliance Q3 Update")
        self.assertIsNotNone(article.retrieval_time)


if __name__ == "__main__":
    unittest.main()
