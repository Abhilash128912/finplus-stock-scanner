import datetime

from src.btst import events


def test_parse_keeps_only_results_inside_the_window():
    rows = [{"symbol": "TCS", "purpose": "Financial Results/Dividend", "date": "18-Dec-2026"},
            {"symbol": "TCS", "purpose": "Financial Results", "date": "18-Dec-2026"},
            {"symbol": "INFY", "purpose": "Fund Raising", "date": "18-Dec-2026"},
            {"symbol": "WIPRO", "purpose": "Financial Results", "date": "20-Jan-2027"},
            {"symbol": "OLD", "purpose": "Financial Results", "date": "01-Dec-2026"}]
    assert events.parse(rows, datetime.date(2026, 12, 16)) == [{"symbol": "TCS", "date": "2026-12-18"}]


def test_nse_down_is_reported_not_guessed(monkeypatch):
    monkeypatch.setattr(events.NSEClient, "get", lambda self, path, timeout=10.0: None)
    monkeypatch.setitem(events._cache, "items", None)
    assert events.upcoming() == {"ok": False, "items": []}
