"""Tests for direct TradingView scanner integration in research_agent.stock_data."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from research_agent import stock_data


def test_stock_data_does_not_depend_on_tradingview_screener() -> None:
    assert not hasattr(stock_data, "Query")


def test_search_stock_price_formats_scanner_response(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "totalCount": 1,
        "data": [
            {
                "s": "NSENG:UBA",
                "d": ["UBA", "United Bank for Africa PLC", 37, 3.351955, 37, 35.9, 11733650],
            }
        ],
    }
    captured: dict = {}

    def fake_post(url: str, *, json: dict, headers: dict, timeout: int):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        return mock_resp

    monkeypatch.setattr(stock_data.requests, "post", fake_post)

    out = stock_data.search_stock_price.invoke({"ticker": "NSENG:UBA"})

    assert captured["url"] == "https://scanner.tradingview.com/global/scan"
    assert captured["json"]["symbols"]["tickers"] == ["NSENG:UBA"]
    assert captured["timeout"] == 15
    assert "NSENG:UBA" in out
    assert "United Bank for Africa PLC" in out
    assert "37" in out
    assert "11733650" in out


def test_search_stock_price_handles_empty_data(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"totalCount": 0, "data": []}
    monkeypatch.setattr(stock_data.requests, "post", lambda *a, **kw: mock_resp)

    out = stock_data.search_stock_price.invoke({"ticker": "NSENG:FAKE"})
    assert "No data for 'NSENG:FAKE'" in out


def test_search_stock_price_retries_and_falls_back_on_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("research_agent.retrieval.time.sleep", lambda _: None)

    def fail_post(*args, **kwargs):
        raise requests.RequestException("boom")

    monkeypatch.setattr(stock_data.requests, "post", fail_post)

    out = stock_data.search_stock_price.invoke({"ticker": "NSENG:UBA"})
    assert "temporarily unavailable" in out
    assert "boom" in out
