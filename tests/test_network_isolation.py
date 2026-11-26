import socket
import pytest
import requests
import httpx
from src.utils.network_guard import NetworkBlockedError
from src.notifications.ntfy_dispatcher import NTFYDispatcher
from src.paper.live_paper_tracker import LivePaperTracker
from src.storage.firestore_backend import FirestoreBackend

def test_outbound_socket_strictly_blocked():
    """Verify that any attempt to open an external socket raises NetworkBlockedError."""
    s = socket.socket()
    with pytest.raises(NetworkBlockedError):
        s.connect(("8.8.8.8", 53))

def test_outbound_requests_strictly_blocked():
    """Verify that any unmocked requests call raises NetworkBlockedError."""
    with pytest.raises(NetworkBlockedError):
        requests.get("https://script.google.com/test", timeout=1)

def test_outbound_httpx_strictly_blocked():
    """Verify that any unmocked httpx call raises NetworkBlockedError."""
    with pytest.raises(NetworkBlockedError):
        httpx.get("https://ntfy.sh/test", timeout=1)

def test_ntfy_dispatcher_returns_immediately_in_test(monkeypatch):
    """Verify NTFYDispatcher._safe_post returns False without any network call when FINPLUS_ENV=test."""
    monkeypatch.setenv("FINPLUS_ENV", "test")
    dispatcher = NTFYDispatcher()
    # Even if alerts_enabled is True and RENDER is True, test mode must immediately abort
    monkeypatch.setenv("RENDER", "true")
    dispatcher.alerts_enabled = True
    sent = dispatcher._safe_post("https://ntfy.sh/test", "Test Message", {}, alert_type="ROUTINE", force=True)
    assert sent is False

def test_sheet_sync_returns_immediately_in_test(tmp_path, monkeypatch):
    """Verify LivePaperTracker._push_trade_to_google_sheet returns immediately without network call when FINPLUS_ENV=test."""
    monkeypatch.setenv("FINPLUS_ENV", "test")
    tracker = LivePaperTracker(db_path=str(tmp_path / "test_iso.db"))
    # Calling push with real-looking data must not make any outbound requests
    # If it attempted requests.post, it would raise NetworkBlockedError
    tracker._push_trade_to_google_sheet({
        "symbol": "RELIANCE",
        "action": "BUY",
        "entry_price": 2500.0,
        "exit_price": 2550.0
    })

def test_firestore_can_write_returns_false_in_test(monkeypatch):
    """Verify FirestoreBackend.can_write returns False immediately in test environment."""
    monkeypatch.setenv("FINPLUS_ENV", "test")
    backend = FirestoreBackend()
    assert backend.can_write() is False
    assert backend.can_write(is_critical=True) is False
    assert backend.can_write(is_paper_trade=True) is False
