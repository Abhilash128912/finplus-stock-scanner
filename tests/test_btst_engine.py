"""BTST engine: universe from the instrument master, expiry choice, strike within budget, scoring and the Journal pick."""
import datetime
from pathlib import Path

import pytest

from src.btst import engine as E

CSV = Path(__file__).resolve().parent.parent / "data" / "cache" / "instruments_fno_20261201.csv"


def _instruments():
    from src.feeds.option_quote_provider import IndstocksQuoteProvider
    p = IndstocksQuoteProvider.__new__(IndstocksQuoteProvider)
    p._instruments_cache, p._instruments_by_symbol = {}, {}
    p._parse_instruments_csv(CSV)
    seen, out = set(), []
    for items in p._instruments_by_symbol.values():
        for it in items:
            if it["scrip_code"] not in seen:
                seen.add(it["scrip_code"]); out.append(it)
    return out


def _bars(n=80, up=True):
    out, p = [], 1000.0
    for i in range(n):
        p *= 1.004 if up else 0.996
        out.append({"t": i, "o": p * 0.998, "h": p * 1.006, "l": p * 0.994, "c": p * (1.005 if up else 0.995), "v": 1})
    return out


@pytest.mark.skipif(not CSV.exists(), reason="instrument master not cached")
def test_universe_strike_and_pick(monkeypatch):
    eng = E.BTSTEngine(lambda: None, lambda s: None, lambda s: [], _instruments)
    con = eng.contracts()
    assert con["BAJAJ-AUTO"]["lot"] == 75 and con["RELIANCE"]["lot"] == 500  # hyphenated tickers parsed right
    exp = eng.pick_expiry(con["RELIANCE"]["rows"], datetime.date(2026, 12, 3))
    assert exp == "2026-12-29"
    assert eng.pick_expiry(con["RELIANCE"]["rows"], datetime.date(2026, 12, 22)) == "2026-12-29"  # nearest expiry, labelled

    spot = 1500.0
    strikes = [{"k": k, "ce": {"ltp": max(0.6, 30 - (k - spot) / 4), "oi": 1000, "doi": 50, "iv": 25, "vol": 10},
                "pe": {"ltp": max(0.6, 30 - (spot - k) / 4), "oi": 3000, "doi": 400, "iv": 26, "vol": 10}}
               for k in range(1400, 1620, 10)]
    chain = {"spot": spot, "strikes": strikes, "pcr": 1.3, "ce_doi": 1000, "pe_doi": 8000, "call_wall": 1600,
             "put_wall": 1490, "atm_iv": 25}
    monkeypatch.setattr(eng, "daily_bars", lambda s: _bars())
    monkeypatch.setattr(eng, "chain", lambda s, e: chain)
    monkeypatch.setattr(eng, "futures", lambda s: {"buildup": "LONG BUILD-UP", "price_chg_pct": 1.2, "oi_chg_pct": 4})
    monkeypatch.setattr(eng, "news", lambda s: {"count": 2, "score": 1, "headlines": ["Reliance shares rally"]})
    ctx = {"regime": "UPTREND", "vix": 14, "sectors": {"NIFTY OIL & GAS": 0.8}}
    r = eng.analyse("RELIANCE", con["RELIANCE"], ctx, {}, datetime.date(2026, 12, 3))
    assert r["direction"] == "CE" and r["confidence"] >= 60
    pk = r["strike"]["pick"]
    assert pk["type"] == "CE" and pk["strike"] > spot and pk["lot_cost"] <= 3000
    assert r["strike"]["within_2000"]["lot_cost"] <= 2000
    jp = E.journal_pick(r)
    assert jp["market"] == "NSE_BTST" and jp["stop_loss"] == round(jp["entry"] * 0.5, 2) and jp["target"] == round(jp["entry"] * 2, 2)
    assert jp["scrip_code"].startswith("NFO_") and "DEC" in jp["instrument"]

    # results inside the holding window cut confidence
    r2 = eng.analyse("RELIANCE", con["RELIANCE"], ctx, {"RELIANCE": ["05 Dec: Financial results"]}, datetime.date(2026, 12, 3))
    assert r2["confidence"] == r["confidence"] - 15 and any("event" in f for f in r2["flags"])


@pytest.mark.skipif(not CSV.exists(), reason="instrument master not cached")
def test_expiry_labels_and_no_calls(monkeypatch):
    eng = E.BTSTEngine(lambda: None, lambda s: None, lambda s: [], _instruments)
    con = eng.contracts()
    monkeypatch.setattr(eng, "daily_bars", lambda s: _bars())
    monkeypatch.setattr(eng, "chain", lambda s, e: {"strikes": []})
    monkeypatch.setattr(eng, "futures", lambda s: {})
    monkeypatch.setattr(eng, "news", lambda s: {"count": 0, "score": 0, "headlines": []})
    ctx = {"regime": None, "vix": 14, "sectors": {}}
    r = eng.analyse("TCS", con["TCS"], ctx, {}, datetime.date(2026, 12, 22))   # 7 days left
    assert any("EXPIRES IN 7 DAYS" in f and "exit by 26 Dec" in f for f in r["flags"]) and not r.get("no_call")
    r = eng.analyse("TCS", con["TCS"], ctx, {}, datetime.date(2026, 12, 26))   # 3 days left
    assert r.get("no_call") and E.journal_pick(r) is None
