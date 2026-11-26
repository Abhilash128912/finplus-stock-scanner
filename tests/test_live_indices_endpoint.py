import pytest
import time
from unittest.mock import MagicMock, AsyncMock, patch
from fastapi.testclient import TestClient
from src.api.server import app

client = TestClient(app)

def test_live_indices_live_synced(monkeypatch):
    """When App 1 breadth data is fresh, /api/live-indices returns LIVE_SYNCED with exchange_ts and fetched_at."""
    now = time.time()
    mock_app1_resp = {
        "status": "success",
        "timestamp": "2026-11-19T10:00:00Z",
        "broad_market": {
            "nifty_spot": 24500.5,
            "sensex_spot": 80200.0,
            "nifty_change_pct": 0.45,
            "sensex_change_pct": 0.50,
            "data_status": "OK",
            "tick_age": 2.5,
            "exchange_ts": now - 2.5,
            "fetched_at": now
        },
        "market_regime": {"data_status": "OK"}
    }

    class MockHttpxResponse:
        status_code = 200
        def json(self):
            return mock_app1_resp

    class MockAsyncClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass
        async def get(self, url):
            return MockHttpxResponse()

    monkeypatch.setattr("httpx.AsyncClient", lambda *args, **kwargs: MockAsyncClient())

    resp = client.get("/api/live-indices")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "LIVE_SYNCED"
    assert data["nifty_spot"] == 24500.5
    assert data["sensex_spot"] == 80200.0
    assert data["exchange_ts"] == pytest.approx(now - 2.5, abs=0.1)
    assert data["fetched_at"] == pytest.approx(now, abs=0.1)

def test_live_indices_stale_tick(monkeypatch):
    """When App 1 breadth data is STALE (>15s), /api/live-indices returns STALE and None for spots."""
    now = time.time()
    mock_app1_resp = {
        "status": "success",
        "timestamp": "2026-11-19T10:00:00Z",
        "broad_market": {
            "nifty_spot": 24500.5,
            "sensex_spot": 80200.0,
            "data_status": "STALE",
            "tick_age": 25.0,
            "exchange_ts": now - 25.0,
            "fetched_at": now
        },
        "market_regime": {"data_status": "STALE"}
    }

    class MockHttpxResponse:
        status_code = 200
        def json(self):
            return mock_app1_resp

    class MockAsyncClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass
        async def get(self, url):
            return MockHttpxResponse()

    monkeypatch.setattr("httpx.AsyncClient", lambda *args, **kwargs: MockAsyncClient())

    resp = client.get("/api/live-indices")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "STALE"
    assert data["nifty_spot"] is None
    assert data["sensex_spot"] is None
    assert data["exchange_ts"] is not None
    assert data["fetched_at"] is not None

def test_live_indices_market_closed(monkeypatch):
    """When outside market hours, /api/live-indices returns MARKET_CLOSED."""
    now = time.time()
    mock_app1_resp = {
        "status": "success",
        "timestamp": "2026-11-19T18:00:00Z",
        "broad_market": {
            "nifty_spot": 24500.5,
            "sensex_spot": 80200.0,
            "data_status": "MARKET_CLOSED",
            "tick_age": 999.0,
            "exchange_ts": now - 999.0,
            "fetched_at": now
        },
        "market_regime": {"data_status": "MARKET_CLOSED"}
    }

    class MockHttpxResponse:
        status_code = 200
        def json(self):
            return mock_app1_resp

    class MockAsyncClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass
        async def get(self, url):
            return MockHttpxResponse()

    monkeypatch.setattr("httpx.AsyncClient", lambda *args, **kwargs: MockAsyncClient())

    resp = client.get("/api/live-indices")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "MARKET_CLOSED"
    assert data["data_status"] == "MARKET_CLOSED"
    assert data["nifty_spot"] == 24500.5
    assert data["sensex_spot"] == 80200.0

def test_live_indices_unavailable_when_all_fail(monkeypatch):
    """When App 1 and broker both fail, /api/live-indices returns UNAVAILABLE."""
    class MockAsyncClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass
        async def get(self, url):
            raise Exception("App 1 connection timeout")

    monkeypatch.setattr("httpx.AsyncClient", lambda *args, **kwargs: MockAsyncClient())
    monkeypatch.setattr("src.utils.indian_market_calendar.is_equity_market_open_ist", lambda: (True, "Market Open"))
    from src.api.server import scheduler
    if scheduler.indmoney_feed:
        monkeypatch.setattr(scheduler.indmoney_feed, "fetch_batch_quotes", lambda *args, **kwargs: {})

    resp = client.get("/api/live-indices")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "UNAVAILABLE"
    assert data["nifty_spot"] is None
    assert data["sensex_spot"] is None

def test_live_indices_partial_status_never_live_synced_when_index_null(monkeypatch):
    """
    Requirement 5: Top-level status for /api/live-indices must be MARKET_CLOSED or PARTIAL,
    never LIVE_SYNCED when any index is null.
    """
    now = time.time()
    mock_app1_resp = {
        "status": "success",
        "timestamp": "2026-11-19T10:00:00Z",
        "broad_market": {
            "nifty_spot": 25514.3,
            "sensex_spot": None,  # Sensex is null
            "nifty_change_pct": 1.14,
            "sensex_change_pct": 0.0,
            "data_status": "OK",
            "tick_age": 2.0,
            "exchange_ts": now - 2.0,
            "fetched_at": now
        },
        "market_regime": {"data_status": "OK"}
    }

    class MockHttpxResponse:
        status_code = 200
        def json(self):
            return mock_app1_resp

    class MockAsyncClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass
        async def get(self, url):
            return MockHttpxResponse()

    monkeypatch.setattr("httpx.AsyncClient", lambda *args, **kwargs: MockAsyncClient())

    resp = client.get("/api/live-indices")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "PARTIAL"
    assert data["status"] != "LIVE_SYNCED"
    assert data["nifty_spot"] == 25514.3
    assert data["sensex_spot"] is None

def test_freeze_detector_unchanged_price_marks_suspect_frozen(monkeypatch):
    """
    Requirement 1d: During market hours, if live_price is unchanged for > 30s (e.g. 31s),
    data_status must be SUSPECT_FROZEN and ltp is None (treated like STALE: no signals).
    """
    import requests
    from src.paper.indmoney_live_feed import INDMoneyLiveFeed

    feed = INDMoneyLiveFeed()
    feed._quote_cache.clear()
    feed.last_known_price["SENSEX"] = 82000.0
    now = time.time()
    feed.last_change_at["SENSEX"] = now - 31.0  # Unchanged for 31s

    if feed.auth_client:
        monkeypatch.setattr(feed.auth_client, "get_auth_headers", lambda: {"Authorization": "Bearer mock_token"})

    monkeypatch.setattr("src.utils.indian_market_calendar.is_equity_market_open_ist", lambda: (True, "Market Open"))

    class MockQuoteResp:
        status_code = 200
        headers = {}
        def json(self):
            return {
                "status": "success",
                "data": {
                    "BIDX_40000006": {
                        "live_price": 82000.0,
                        "day_change": 100.0,
                        "day_change_percentage": 0.12
                    }
                }
            }

    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: MockQuoteResp())
    quotes = feed.fetch_batch_quotes(["SENSEX"], force=True)
    sx_quote = quotes.get("SENSEX", {})
    assert sx_quote.get("feed_status") == "SUSPECT_FROZEN"
    assert sx_quote.get("data_status") == "SUSPECT_FROZEN"
    assert sx_quote.get("ltp") is None, "SUSPECT_FROZEN must return None for ltp (like STALE)"


def test_freeze_detector_changing_price_marks_live(monkeypatch):
    """
    Requirement 1d: During market hours, if live_price changes,
    data_status must be LIVE and ltp is returned.
    """
    import requests
    from src.paper.indmoney_live_feed import INDMoneyLiveFeed

    feed = INDMoneyLiveFeed()
    feed._quote_cache.clear()
    feed.last_known_price["SENSEX"] = 82000.0
    feed.last_change_at["SENSEX"] = time.time() - 40.0  # was frozen

    if feed.auth_client:
        monkeypatch.setattr(feed.auth_client, "get_auth_headers", lambda: {"Authorization": "Bearer mock_token"})

    monkeypatch.setattr("src.utils.indian_market_calendar.is_equity_market_open_ist", lambda: (True, "Market Open"))

    class MockQuoteResp:
        status_code = 200
        headers = {}
        def json(self):
            return {
                "status": "success",
                "data": {
                    "BIDX_40000006": {
                        "live_price": 82050.0,  # Changed from 82000.0!
                        "day_change": 150.0,
                        "day_change_percentage": 0.18
                    }
                }
            }

    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: MockQuoteResp())
    quotes = feed.fetch_batch_quotes(["SENSEX"], force=True)
    sx_quote = quotes.get("SENSEX", {})
    assert sx_quote.get("feed_status") == "LIVE"
    assert sx_quote.get("data_status") == "LIVE"
    assert sx_quote.get("ltp") == 82050.0


def test_outside_market_hours_marks_market_closed(monkeypatch):
    """
    Requirement 1d: Outside market hours, data_status must be MARKET_CLOSED.
    """
    import requests
    from src.paper.indmoney_live_feed import INDMoneyLiveFeed

    feed = INDMoneyLiveFeed()
    feed._quote_cache.clear()

    if feed.auth_client:
        monkeypatch.setattr(feed.auth_client, "get_auth_headers", lambda: {"Authorization": "Bearer mock_token"})

    monkeypatch.setattr("src.utils.indian_market_calendar.is_equity_market_open_ist", lambda: (False, "Market Closed"))

    class MockQuoteResp:
        status_code = 200
        headers = {}
        def json(self):
            return {
                "status": "success",
                "data": {
                    "BIDX_40000006": {
                        "live_price": 82000.0,
                        "day_change": 100.0,
                        "day_change_percentage": 0.12
                    }
                }
            }

    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: MockQuoteResp())
    quotes = feed.fetch_batch_quotes(["SENSEX"], force=True)
    sx_quote = quotes.get("SENSEX", {})
    assert sx_quote.get("feed_status") == "MARKET_CLOSED"
    assert sx_quote.get("data_status") == "MARKET_CLOSED"


def test_indmoney_feed_http_error_clears_value_and_exchange_ts(monkeypatch):
    """
    Requirement 1d / Requirement 3: On any HTTP error, clear value AND exchange_ts (both None),
    set data_status to UNAVAILABLE.
    """
    import requests
    from src.paper.indmoney_live_feed import INDMoneyLiveFeed

    feed = INDMoneyLiveFeed()
    feed._quote_cache["SENSEX"] = {
        "symbol": "SENSEX",
        "ltp": 82000.0,
        "exchange_ts": 1795000000.0,
        "feed_status": "LIVE"
    }

    if feed.auth_client:
        monkeypatch.setattr(feed.auth_client, "get_auth_headers", lambda: {"Authorization": "Bearer mock_token"})
        monkeypatch.setattr(feed.auth_client, "force_refresh_token", lambda: None, raising=False)
        monkeypatch.setattr(feed.auth_client, "generate_fresh_token", lambda *args, **kwargs: "mock_tok", raising=False)

    monkeypatch.setattr("src.utils.indian_market_calendar.is_equity_market_open_ist", lambda: (True, "Market Open"))

    class MockErrResp:
        status_code = 500
        headers = {}
        text = "Internal Server Error"
        def json(self):
            return {"message": "Server Error", "success": False}

    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: MockErrResp())
    quotes = feed.fetch_batch_quotes(["SENSEX"], force=True)
    sx_quote = quotes.get("SENSEX", {})
    assert sx_quote.get("ltp") is None
    assert sx_quote.get("exchange_ts") is None
    assert sx_quote.get("data_status") == "UNAVAILABLE"
    assert "SENSEX" not in feed._quote_cache or feed._quote_cache["SENSEX"].get("ltp") is None
