"""Lot sizes and share codes follow the broker's lists, not the files saved with the app."""
import datetime

from src.feeds import broker_lists as L

HEAD = "EXCH,SEGMENT,SECURITY_ID,TRADING_SYMBOL,SERIES"


def test_share_codes_only_nse_eq():
    rows = [HEAD, "NSE,E,1,AAA,EQ", "NSE,E,2,BBB,BE", "BSE,E,3,CCC,EQ", "NSE,E,4,DDD,EQ"]
    assert L.share_codes(rows) == {"AAA": "NSE_1", "DDD": "NSE_4"}


def test_new_codes_are_added_and_known_ones_kept(monkeypatch):
    reg = {"AAA": "NSE_1", "NIFTY": "NIDX_1"}
    assert L.add_codes(reg, {"AAA": "NSE_9", "NEWCO": "NSE_5"}) == 0 and "NEWCO" not in reg      # a broken short list
    monkeypatch.setattr(L, "MIN_SHARES", 2)
    assert L.add_codes(reg, {"AAA": "NSE_9", "NEWCO": "NSE_5"}) == 1
    assert reg == {"AAA": "NSE_1", "NIFTY": "NIDX_1", "NEWCO": "NSE_5"}


def test_lot_of_the_nearest_live_contract():
    c = {"SENSEX": [{"expiry": "2026-12-31", "lot_units": 20}, {"expiry": "2027-01-07", "lot_units": 25}]}
    assert L.nearest_lots(c, datetime.date(2026, 12, 31)) == {"SENSEX": 20}
    assert L.nearest_lots(c, datetime.date(2027, 1, 1)) == {"SENSEX": 25}


def test_lots_corrected_in_place():
    u = [{"symbol": "SENSEX", "category": "INDEX_OPTIONS", "lot_size": 20}, {"symbol": "AAA", "category": "INTRADAY_CASH", "lot_size": 1}]
    assert L.apply_lots(u, {"SENSEX": 25, "AAA": 700}) == {"SENSEX": [20, 25]}
    assert u[0]["lot_size"] == 25 and u[1]["lot_size"] == 1

