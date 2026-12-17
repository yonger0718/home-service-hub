"""Mocked TWSE unit tests that stay in the default test run."""

import pytest
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from app.services.twse_client import reset_twse_client_state
from app.services.twse_service import fetch_raw_quotes, get_stock_quotes, parse_twse_msg_array


class _FakeResponse:
    def __init__(self, text: str):
        self.text = text
        self.status_code = 200

    def raise_for_status(self):
        return None


SAMPLE_TWSE_JSON = """{"msgArray":[{"c":"0050","n":"元大台灣50","z":"81.1500","y":"81.1000","t":"13:30:00"},{"c":"00919","n":"群益台灣精選高息","z":"24.6000","y":"24.2700","t":"13:30:00"}],"rtcode":"0000"}"""


class TestTWSEServiceMocked(unittest.TestCase):
    def setUp(self):
        reset_twse_client_state()

    @patch("app.services.twse_client.requests.get")
    def test_fetch_raw_quotes_from_text(self, mock_get):
        mock_get.return_value = _FakeResponse("\ufeffcallback(" + SAMPLE_TWSE_JSON + ");")
        data = fetch_raw_quotes(["0050.TW", "00919"])
        self.assertIn("msgArray", data)
        self.assertEqual(data["msgArray"][0]["c"], "0050")

    def test_parse_twse_msg_array(self):
        msg_array = [
            {"c": "0050", "n": "元大台灣50", "z": "81.1500", "y": "81.1000", "t": "13:30:00"},
            {"c": "00919", "n": "群益台灣精選高息", "z": "24.6000", "y": "24.2700", "t": "13:30:00"},
        ]
        parsed = parse_twse_msg_array(msg_array, ["0050", "00919"])
        self.assertEqual(set(parsed.keys()), {"0050", "00919"})
        self.assertEqual(parsed["0050"]["current_price"], Decimal("81.1500"))
        self.assertEqual(parsed["00919"]["yesterday_close"], Decimal("24.2700"))

    @patch("app.services.twse_client.requests.get")
    def test_get_stock_quotes(self, mock_get):
        mock_get.return_value = _FakeResponse("callback(" + SAMPLE_TWSE_JSON + ");")
        quotes = get_stock_quotes(["0050.TW", "00919"])
        self.assertEqual(set(quotes.keys()), {"0050", "00919"})
        requested_url = mock_get.call_args.kwargs.get("url") or mock_get.call_args.args[0]
        self.assertIn("tse_0050.tw", requested_url)
        self.assertIn("tse_00919.tw", requested_url)

    def test_parse_twse_msg_array_date_from_trade_price(self):
        msg_array = [
            {"c": "0050", "n": "元大台灣50", "z": "81.1500", "y": "81.1000", "t": "13:30:00", "d": "20260605"},
        ]
        parsed = parse_twse_msg_array(msg_array, ["0050"])
        self.assertEqual(parsed["0050"]["current_price"], Decimal("81.1500"))
        self.assertEqual(parsed["0050"]["date"], date(2026, 6, 5))

    def test_parse_twse_msg_array_date_from_bid_or_ask_fallback(self):
        msg_array = [
            {
                "c": "0050",
                "n": "元大台灣50",
                "z": "-",
                "a": "81.2000_81.2500_",
                "b": "-",
                "y": "81.1000",
                "d": "20260605",
            },
            {
                "c": "00919",
                "n": "群益台灣精選高息",
                "z": "-",
                "a": "-",
                "b": "24.5500_24.5000_",
                "y": "24.2700",
                "d": "20260605",
            },
        ]
        parsed = parse_twse_msg_array(msg_array, ["0050", "00919"])
        self.assertEqual(parsed["0050"]["current_price"], Decimal("81.2000"))
        self.assertEqual(parsed["0050"]["date"], date(2026, 6, 5))
        self.assertEqual(parsed["00919"]["current_price"], Decimal("24.5500"))
        self.assertEqual(parsed["00919"]["date"], date(2026, 6, 5))

    def test_parse_twse_msg_array_date_none_on_yesterday_close_fallback(self):
        msg_array = [
            {
                "c": "0050",
                "n": "元大台灣50",
                "z": "-",
                "pz": "-",
                "a": "-",
                "b": "-",
                "y": "81.1000",
                "d": "20260605",
            },
        ]
        parsed = parse_twse_msg_array(msg_array, ["0050"])
        self.assertEqual(parsed["0050"]["current_price"], Decimal("81.1000"))
        self.assertIsNone(parsed["0050"]["date"])

    def test_parse_twse_msg_array_invalid_or_missing_date_returns_none(self):
        cases = [
            {"c": "0050", "n": "元大台灣50", "z": "81.1500", "y": "81.1000"},
            {"c": "0050", "n": "元大台灣50", "z": "81.1500", "y": "81.1000", "d": ""},
            {"c": "0050", "n": "元大台灣50", "z": "81.1500", "y": "81.1000", "d": "2026-6"},
            {"c": "0050", "n": "元大台灣50", "z": "81.1500", "y": "81.1000", "d": "20261340"},
            {"c": "0050", "n": "元大台灣50", "z": "81.1500", "y": "81.1000", "d": "202606051"},
        ]
        for item in cases:
            with self.subTest(d=item.get("d")):
                parsed = parse_twse_msg_array([item], ["0050"])
                self.assertEqual(parsed["0050"]["current_price"], Decimal("81.1500"))
                self.assertIsNone(parsed["0050"]["date"])


if __name__ == "__main__":
    unittest.main()
