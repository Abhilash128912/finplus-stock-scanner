import datetime
import time
import types

import pytest

import src.api.server as server
from src.utils import indian_market_calendar as cal


def test_2027_weekday_holidays_are_the_official_ones():
    days = sorted(d for d in cal.NSE_TRADING_HOLIDAYS if d.startswith("2027") and datetime.date.fromisoformat(d).weekday() < 5)
    assert days == ["2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19",
                    "2027-05-17", "2027-06-16", "2027-10-29"]


@pytest.mark.parametrize("day,hour,is_open", [((1, 26), 20, False), ((1, 1), 11, True), ((1, 1), 18, False), ((3, 22), 11, False), ((3, 22), 18, True)])
def test_mcx_2027(monkeypatch, day, hour, is_open):
    monkeypatch.setattr(cal, "get_current_ist_datetime", lambda: cal.IST.localize(datetime.datetime(2027, *day, hour)))
    assert cal.is_mcx_market_open_ist()[0] is is_open


@pytest.mark.parametrize("minutes,intraday,status", [(31, "0", "GREEN"), (80, "0", "RED"), (3, "1", "RED"), (1, "1", "GREEN")])
def test_feed_is_stale_only_after_a_missed_scan(monkeypatch, minutes, intraday, status):
    monkeypatch.setenv("INTRADAY_CALLS", intraday)
    monkeypatch.delenv("SCAN_INTERVAL_SECONDS", raising=False)
    monkeypatch.setattr(cal, "is_equity_market_open_ist", lambda: (True, ""))
    monkeypatch.setattr(server, "scheduler", types.SimpleNamespace(indmoney_feed=types.SimpleNamespace(fetched_at={"x": time.time() - minutes * 60})))
    assert server.data_feed_state()["status"] == status
