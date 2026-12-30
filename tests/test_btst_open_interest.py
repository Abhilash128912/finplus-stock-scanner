"""BTST open interest: futures-only build-up scored by size, missing data shown, change in OI for the backup chain."""
import datetime

import pytest

from src.btst import engine as E
from src.btst import oi_history as H

TODAY = datetime.date(2026, 12, 22)
INFO = {"lot": 500, "rows": [{"expiry": "2026-12-29", "strike": float(k), "opt_type": t, "scrip_code": f"NFO_{k}{t}",
                              "trading_symbol": f"RELIANCE {k} {t}"} for k in range(1100, 1400, 10) for t in ("CE", "PE")]}
CTX = {"regime": "DOWNTREND", "vix": 14, "sectors": {}}


def _leg(ltp=5.0, oi=1000.0, doi=0.0):
    return {"ltp": ltp, "oi": oi, "doi": doi, "iv": 25, "vol": 10}


def _engine(monkeypatch, futures=None, chain=None):
    eng = E.BTSTEngine(lambda: None, lambda s: None, lambda s: [], lambda: [])
    bars, p = [], 2000.0
    for i in range(80):
        p *= 0.996
        bars.append({"t": i, "o": p * 1.002, "h": p * 1.006, "l": p * 0.994, "c": p * 0.995, "v": 1})
    monkeypatch.setattr(eng, "daily_bars", lambda s: bars)
    monkeypatch.setattr(eng, "news", lambda s: {"count": 0, "score": 0, "headlines": []})
    strikes = [{"k": float(k), "ce": _leg(), "pe": _leg()} for k in range(1100, 1400, 10)]
    monkeypatch.setattr(eng, "chain", lambda s, e: chain or eng._chain_summary(1235.0, strikes, "NSE"))
    if futures is not None:
        monkeypatch.setattr(eng, "futures", lambda s: futures)
    return eng


def _fut(label, oi, scope="futures"):
    return {"buildup": label, "price_chg_pct": -1.0, "oi_chg_pct": oi, "scope": scope}


# ---- 1. size of the build-up
@pytest.mark.parametrize("label,oi,points", [
    ("SHORT BUILD-UP", 3.0, -15), ("SHORT BUILD-UP", 39.0, -15), ("SHORT BUILD-UP", 1.0, -5),
    ("LONG BUILD-UP", 1.5, 8), ("SHORT COVERING", -3.0, 7), ("LONG UNWINDING", -0.04, 0), ("LONG UNWINDING", -1.5, -4),
])
def test_points_grow_with_the_size_of_the_oi_change(label, oi, points):
    assert E.buildup_points(label, oi) == points


def test_no_points_without_a_label_or_a_size():
    assert E.buildup_points(None, 5.0) == 0 and E.buildup_points("LONG BUILD-UP", None) == 0


def test_a_tiny_oi_change_does_not_count_as_agreement(monkeypatch):
    big = _engine(monkeypatch, _fut("SHORT BUILD-UP", 4.0)).analyse("RELIANCE", INFO, CTX, {}, TODAY)
    tiny = _engine(monkeypatch, _fut("SHORT BUILD-UP", 0.3)).analyse("RELIANCE", INFO, CTX, {}, TODAY)
    assert big["agree"] == tiny["agree"] + 1


# ---- 2. futures only, all expiries, not mixed with options
def _nse(eng, answers):
    def get(path, timeout=10.0):
        return next((v for k, v in answers.items() if k in path), None)
    eng.nse.get = get


CONTRACTS = {"data": [   # Reliance, 22 Dec 2026: the near month rolls into January
    {"instrumentType": "FUTSTK", "expiryDate": "25-Jan-2027", "openInterest": 179386, "changeinOpenInterest": 11483, "pchange": -0.15, "lastPrice": 1242.3},
    {"instrumentType": "FUTSTK", "expiryDate": "29-Dec-2026", "openInterest": 260009, "changeinOpenInterest": -16580, "pchange": -0.11, "lastPrice": 1234.4},
    {"instrumentType": "FUTSTK", "expiryDate": "23-Feb-2027", "openInterest": 49942, "changeinOpenInterest": 6579, "pchange": -0.09, "lastPrice": 1252.4},
    {"instrumentType": "OPTSTK", "expiryDate": "29-Dec-2026", "openInterest": 999999, "changeinOpenInterest": -99999, "pchange": 5, "lastPrice": 5}]}


def test_futures_oi_adds_up_all_expiries_and_leaves_options_out():
    eng = E.BTSTEngine(lambda: None, lambda s: None, lambda s: [], lambda: [])
    _nse(eng, {"getSymbolDerivativesData": CONTRACTS})
    eng._spurts = {"RELIANCE": {"oi_chg_pct": -1.49, "price": 1235}}
    f = eng.futures("RELIANCE")
    assert f["oi_chg_pct"] == 0.3 and f["buildup"] == "SHORT BUILD-UP" and f["scope"] == "futures"
    assert f["price_chg_pct"] == -0.11 and f["price"] == 1234.4 and f["oi"] == 489337


def test_combined_figure_is_only_a_labelled_fallback(monkeypatch):
    eng = _engine(monkeypatch)
    _nse(eng, {})
    eng._spurts = {"RELIANCE": {"oi_chg_pct": 3.2, "price": 1235}}
    r = eng.analyse("RELIANCE", INFO, CTX, {}, TODAY)
    assert r["futures"]["scope"] == "futures+options" and r["parts"]["futures_oi"] == -15
    assert any("futures and options together" in f for f in r["flags"])


# ---- 3. missing data is shown
def test_missing_futures_data_is_flagged_and_reaches_the_journal(monkeypatch):
    r = _engine(monkeypatch, {}).analyse("RELIANCE", INFO, CTX, {}, TODAY)
    assert r["parts"]["futures_oi"] == 0 and any("futures OI missing" in f for f in r["flags"])
    assert "futures OI missing" in E.journal_pick(r)["reason"]


def test_index_without_futures_is_not_flagged(monkeypatch):
    r = _engine(monkeypatch, {}).analyse("MIDCPNIFTY", INFO, CTX, {}, TODAY)
    assert not any("futures OI" in f for f in r["flags"])


def test_futures_note_is_never_cut_from_the_journal_reason(monkeypatch):
    r = _engine(monkeypatch, _fut("SHORT BUILD-UP", 4.0)).analyse("RELIANCE", INFO, CTX, {}, TODAY)
    r["notes"] = ["a very long chart note number %d that takes up a lot of the room" % i for i in range(6)] + r["notes"]
    reason = E.journal_pick(r)["reason"]
    assert "short build-up (price -1.0%, OI 4.0%)" in reason and len(reason) <= 300


# ---- 4. backup chain: change in OI from yesterday's saved figures
def _broker(monkeypatch, prev):
    eng = E.BTSTEngine(lambda: {"a": "b"}, lambda s: "NSE_1", lambda s: [], lambda: [])
    eng._contracts_cache = {"RELIANCE": INFO}
    eng.nse.get = lambda *a, **k: None

    class R:
        status_code = 200

        def __init__(self, data):
            self._d = data

        def json(self):
            return {"data": self._d}

    def get(url, headers=None, timeout=None, params=None):
        codes = params["scrip-codes"].split(",")
        return R({c: {"live_price": 1235.0 if c == "NSE_1" else 5.0, "open_interest": 1500 if c.endswith("PE") else 1000,
                      "volume": 5} for c in codes})
    monkeypatch.setattr(E.requests, "get", get)
    monkeypatch.setattr(E.time, "sleep", lambda s: None)
    monkeypatch.setattr(eng, "previous_oi", lambda sym, expiry: prev)
    return eng


def test_backup_chain_uses_saved_oi_to_see_fresh_writing(monkeypatch):
    prev = {float(k): {"ce": 1000.0, "pe": 1000.0} for k in range(1100, 1400, 10)}
    ch = _broker(monkeypatch, prev).chain("RELIANCE", "2026-12-29")
    assert ch["source"] == "broker" and ch["doi_known"] and ch["ce_doi"] == 0 and ch["pe_doi"] == 500 * len(ch["strikes"])


def test_strikes_without_a_saved_figure_are_left_out(monkeypatch):
    ch = _broker(monkeypatch, {1200.0: {"ce": 1000.0, "pe": 1000.0}, 1210.0: {"ce": 1000.0}}).chain("RELIANCE", "2026-12-29")
    assert ch["pe_doi"] == 500 and ch["ce_doi"] == 0


def test_backup_chain_without_saved_oi_is_flagged(monkeypatch):
    ch = _broker(monkeypatch, {}).chain("RELIANCE", "2026-12-29")
    assert ch["doi_known"] is False
    r = _engine(monkeypatch, _fut("SHORT BUILD-UP", 4.0), chain=ch).analyse("RELIANCE", INFO, CTX, {}, TODAY)
    assert any("fresh option writing not checked" in f for f in r["flags"])
    assert "fresh option writing not checked" in E.journal_pick(r)["reason"]


# ---- 5. daily saving
def test_snapshot_keeps_the_backup_sources_own_oi():
    ch = {"source": "broker", "pcr": 0.8, "ce_doi": 0, "pe_doi": 0,
          "strikes": [{"k": 1200.0, "ce": _leg(oi=10), "pe": _leg(oi=20)}]}
    it = H.item("RELIANCE", TODAY, "2026-12-29", {"oi": 5, "oi_chg_pct": 1.0}, ch, {"pcr": 0.9, "ce_doi": 3, "pe_doi": 4})
    assert it["symbol"] == "RELIANCE" and it["day"] == "2026-12-22"
    assert it["data"]["expiry"] == "2026-12-29" and it["data"]["strikes"] == {"1200": [10, 20]}
    assert it["data"]["futures"]["oi"] == 5 and it["data"]["nse"]["ce_doi"] == 3


def test_previous_day_must_be_the_last_market_day():
    rows = [{"symbol": "RELIANCE", "day": "2026-12-24", "data": {"expiry": "2026-12-29", "strikes": {"1200": [10, 20]}}}]
    monday = datetime.date(2026, 12, 28)      # Fri 25 Dec is a holiday
    assert H.previous(rows, "RELIANCE", "2026-12-29", monday) == {1200.0: {"ce": 10.0, "pe": 20.0}}
    assert H.previous(rows, "RELIANCE", "2027-01-25", monday) == {}      # another expiry
    assert H.previous(rows, "RELIANCE", "2026-12-29", datetime.date(2026, 12, 29)) == {}   # two market days old


def test_daily_save_runs_once_after_the_close(monkeypatch):
    from src.btst import service as S
    runs = []
    monkeypatch.setattr(S, "save_daily_oi", lambda now: runs.append(now) or 34)
    at = lambda h, m: datetime.datetime(2026, 12, 22, h, m, tzinfo=E.IST)
    mem = {"picks": "2026-12-22"}
    for t in (at(15, 20), at(15, 40), at(15, 41), at(16, 30)):
        S.save_step(t, mem)
    assert runs == [at(15, 40)]


def test_daily_save_is_tried_again_when_nothing_was_saved(monkeypatch):
    from src.btst import service as S
    runs = []
    monkeypatch.setattr(S, "save_daily_oi", lambda now: runs.append(now) or 0)
    at = lambda m: datetime.datetime(2026, 12, 22, 15, m, tzinfo=E.IST)
    mem = {}
    for m in (40, 41, 51):
        S.save_step(at(m), mem)
    assert runs == [at(40), at(51)]


def test_run_stops_asking_for_futures_after_three_misses_in_a_row():
    eng = E.BTSTEngine(lambda: None, lambda s: None, lambda s: [], lambda: [])
    asked = []
    eng.nse.get = lambda path, timeout=10.0: asked.append(path)
    for s in ("TCS", "INFY", "LT", "MCX", "BSE"):     # an unanswered call can take 20 seconds: 33 of them would delay the picks
        assert eng.futures(s) == {}
    assert len(asked) == 3
    eng.futures_misses = 0      # run() starts every research with a clean count
    eng.futures("TCS")
    assert len(asked) == 4


def test_indstocks_futures_oi_is_shown_but_not_scored_before_expiry(monkeypatch):
    fut = {**_fut("SHORT BUILD-UP", 16.69), "source": "INDstocks", "by_expiry": {"2026-12-29": [1, 1], "2027-01-25": [1, 1]}}      # Maruti, 24-Dec-2026; NSE's record says 0.92 %
    r = _engine(monkeypatch, fut).analyse("RELIANCE", INFO, CTX, {}, TODAY)
    assert r["parts"]["futures_oi"] == 0 and r["futures"]["oi_chg_pct"] == 16.69
    assert any("INDstocks futures OI not scored" in f for f in r["flags"])
    reason = E.journal_pick(r)["reason"]
    assert "INDstocks futures OI not scored" in reason and "short build-up" not in reason
    monkeypatch.setattr(E, "SCORE_BROKER_FUTURES", True)
    assert _engine(monkeypatch, fut).analyse("RELIANCE", INFO, CTX, {}, TODAY)["parts"]["futures_oi"] == -15


@pytest.mark.parametrize("day,usable", [
    ("2026-12-21", True), ("2026-12-22", False), ("2026-12-24", False), ("2026-12-29", False)])
def test_indstocks_futures_oi_is_left_out_only_near_the_expiry(day, usable):
    fut = {"by_expiry": {"2026-12-29": [1, 1], "2027-01-25": [1, 1]}}
    assert E.broker_futures_usable(fut, datetime.date.fromisoformat(day)) is usable


def test_indstocks_futures_oi_counts_after_the_expiry_and_needs_a_known_expiry(monkeypatch):
    fut = {**_fut("SHORT BUILD-UP", 1.0), "source": "INDstocks", "by_expiry": {"2027-01-25": [1, 1]}}
    r = _engine(monkeypatch, fut).analyse("RELIANCE", INFO, CTX, {}, datetime.date(2026, 12, 30))
    assert r["parts"]["futures_oi"] == -5 and "futures OI" in r["backup"] and not r["futures_unscored"]
    assert not E.broker_futures_usable({}, datetime.date(2026, 12, 30))
