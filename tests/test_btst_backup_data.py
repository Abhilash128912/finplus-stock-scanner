"""BTST when NSE does not answer: futures OI, option writing and sector moves from INDstocks, trend retry, honest messages."""
import datetime

import pytest

from src.btst import engine as E
from src.btst import oi_history as H
from src.btst import service as S

TODAY = datetime.datetime.now(E.IST).date()
NEAR, NEXT = (TODAY + datetime.timedelta(days=d) for d in (6, 34))


class Reply:
    def __init__(self, data=None, status=200, text=""):
        self._d, self.status_code, self.text = data, status, text

    def json(self):
        return {"data": self._d}


INDEX_CSV = "EXCH,SEGMENT,SECURITY_ID\nNSE,NIFTY 50,40000001\nNSE,NIFTY INFRA,40000020\nNSE,Nifty Oil and Gas,40000021\nBSE,NIFTY IT,1\n"
FUTS = {"RELIANCE": [{"expiry": NEAR.isoformat(), "scrip_code": "NFO_1"}, {"expiry": NEXT.isoformat(), "scrip_code": "NFO_2"}],
        "TCS": [{"expiry": NEAR.isoformat(), "scrip_code": "NFO_3"}]}
QUOTES = {"NFO_1": {"live_price": 1230.0, "prev_close": 1240.0, "open_interest": 950, "open_interest_change": -5.0},
          "NFO_2": {"live_price": 1238.0, "prev_close": 1248.0, "open_interest": 600, "open_interest_change": 20.0},
          "NIDX_40000020": {"live_price": 99.0, "prev_close": 100.0, "day_change_percentage": -1.0},
          "NIDX_40000021": {"live_price": 100.0, "prev_close": 100.0},      # zero fields are left out of the reply
          "NIDX_40000107": {"live_price": 14.5}}


@pytest.fixture()
def eng(monkeypatch):
    e = E.BTSTEngine(lambda: {"a": "b"}, lambda s: "NSE_1", lambda s: [], lambda: [])
    e.stock_futures = lambda s: FUTS.get(s, [])
    e.nse.get = lambda *a, **k: None
    e.calls = []

    def get(url, headers=None, timeout=None, params=None):
        e.calls.append((url, params))
        if "instruments" in url:
            return Reply(text=INDEX_CSV)
        if "quotes" in url:
            return Reply({c: QUOTES[c] for c in params["scrip-codes"].split(",") if c in QUOTES})
        raise E.requests.ConnectionError()
    monkeypatch.setattr(E.requests, "get", get)
    monkeypatch.setattr(E.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "_saved_oi", lambda: [])
    return e


# ---- NSE itself
def test_nse_is_asked_at_its_new_address():
    assert E.NSE == "https://www.nseindia.in"


def test_nse_failures_keep_their_exact_error(monkeypatch):
    c = E.NSEClient()
    monkeypatch.setattr(E.time, "sleep", lambda s: None)
    monkeypatch.setattr(c.s, "get", lambda *a, **k: Reply(status=403))
    assert c.get("/api/allIndices?x=1") is None
    assert c.errors == {"/api/allIndices": "HTTP 403"}
    monkeypatch.setattr(c.s, "get", lambda *a, **k: Reply({"ok": 1}))
    c.get("/api/allIndices?x=1")
    assert c.errors == {}


# ---- futures OI
def test_broker_futures_oi_adds_up_all_expiries(eng):
    f = eng.futures("RELIANCE")     # 1550 now, 1500 yesterday
    assert f["oi_chg_pct"] == 3.33 and f["scope"] == "futures" and f["source"] == "INDstocks"
    assert f["price_chg_pct"] == -0.81 and f["buildup"] == "SHORT BUILD-UP"


def test_all_broker_futures_are_read_in_one_call(eng):
    eng.futures("RELIANCE"); eng.futures("TCS")
    assert len([c for c in eng.calls if "quotes" in c[0]]) == 1


def test_yesterdays_saved_futures_oi_is_the_backup(eng, monkeypatch):
    rows = [{"symbol": "RELIANCE", "day": H.previous_market_day(TODAY).isoformat(),
             "data": {"futures_oi_by_expiry": {NEAR.isoformat(): 1100, NEXT.isoformat(): 350}}}]
    monkeypatch.setattr(eng, "_saved_oi", lambda: rows)
    assert eng.futures("RELIANCE")["oi_chg_pct"] == 3.33     # INDstocks' own change comes first
    for c in ("NFO_1", "NFO_2"):
        monkeypatch.setitem(QUOTES, c, {k: v for k, v in QUOTES[c].items() if k != "open_interest_change"})
    eng._broker_futures = None
    assert eng.futures("RELIANCE")["oi_chg_pct"] == 6.9      # 1550 against 1450


def test_an_expiry_that_was_not_saved_is_left_out_of_the_comparison(eng, monkeypatch):
    rows = [{"symbol": "RELIANCE", "day": H.previous_market_day(TODAY).isoformat(),
             "data": {"futures_oi_by_expiry": {NEAR.isoformat(): 1100}}}]
    for c in ("NFO_1", "NFO_2"):
        monkeypatch.setitem(QUOTES, c, {k: v for k, v in QUOTES[c].items() if k != "open_interest_change"})
    monkeypatch.setattr(eng, "_saved_oi", lambda: rows)
    assert eng.futures("RELIANCE")["oi_chg_pct"] == -13.64   # 950 against 1100


def test_futures_without_any_change_figure_stay_missing(eng, monkeypatch):
    monkeypatch.setitem(QUOTES, "NFO_3", {"live_price": 2500.0, "prev_close": 2510.0, "open_interest": 700})
    monkeypatch.setitem(QUOTES, "NFO_1", {"live_price": 1.0, "prev_close": 1.0, "open_interest": 1000})
    monkeypatch.setitem(QUOTES, "NFO_2", {"live_price": 1.0, "prev_close": 1.0, "open_interest": 1000})
    assert eng.futures("TCS") == {}


def test_an_omitted_change_means_zero_when_others_have_it(eng, monkeypatch):
    monkeypatch.setitem(QUOTES, "NFO_3", {"live_price": 2500.0, "prev_close": 2510.0, "open_interest": 700})
    assert eng.futures("TCS")["oi_chg_pct"] == 0.0


def test_broker_futures_come_before_the_mixed_nse_figure(eng):
    eng._spurts, eng._day_chg = {"RELIANCE": {"oi_chg_pct": -9.0, "price": 1}}, {"RELIANCE": -1.0}
    assert eng.futures("RELIANCE")["source"] == "INDstocks"
    eng.stock_futures = lambda s: []
    eng._broker_futures = None
    assert eng.futures("RELIANCE")["scope"] == "futures+options"


# ---- option writing from the broker's own change figure
def test_backup_chain_uses_the_brokers_change_when_nothing_is_saved(eng, monkeypatch):
    exp = NEAR.isoformat()
    eng._contracts_cache = {"RELIANCE": {"rows": [{"expiry": exp, "strike": 1230.0, "opt_type": t, "scrip_code": f"NFO_9{t}"} for t in ("CE", "PE")]}}
    monkeypatch.setitem(QUOTES, "NSE_1", {"live_price": 1235.0})
    monkeypatch.setitem(QUOTES, "NFO_9CE", {"live_price": 5, "open_interest": 140, "open_interest_change": 40.0})
    monkeypatch.setitem(QUOTES, "NFO_9PE", {"live_price": 5, "open_interest": 100})
    ch = eng.chain("RELIANCE", exp)
    assert ch["doi_known"] and ch["ce_doi"] == 40 and ch["pe_doi"] == 0


def test_backup_chain_prefers_the_brokers_change_over_saved_figures(eng, monkeypatch):
    monkeypatch.setattr(eng, "previous_oi", lambda *a: {1230.0: {"ce": 0.0, "pe": 0.0}})     # a gap saved as 0
    test_backup_chain_uses_the_brokers_change_when_nothing_is_saved(eng, monkeypatch)


# ---- sector moves
def test_sector_moves_and_vix_come_from_the_broker(eng):
    ctx = eng.market_context()
    assert ctx["sectors"]["NIFTY INFRASTRUCTURE"] == -1.0 and ctx["sectors"]["NIFTY OIL & GAS"] == 0.0
    assert ctx["vix"] == 14.5 and ctx["sector_source"] == "INDstocks"
    assert "NIFTY IT" not in ctx["sectors"]     # the BSE row is not NSE's index; unknown stays unknown
    assert "NIFTY IT" in eng.diag["sectors_not_found"]


def test_nse_sector_moves_win_when_nse_answers(eng):
    eng.nse.get = lambda path, **k: {"data": [{"index": "NIFTY IT", "percentChange": 1.2}]} if "allIndices" in path else None
    ctx = eng.market_context()
    assert ctx["sectors"] == {"NIFTY IT": 1.2} and ctx["sector_source"] == "NSE"


# ---- what was missing
def _row(sym, conf=37, fut=None, chain="broker", sec=1.0, doi=True):
    return {"symbol": sym, "confidence": conf, "futures": fut or {}, "chain": {"source": chain, "doi_known": doi},
            "sector": {"chg_pct": sec}}


def test_data_report_counts_sources_and_gaps():
    fut = {"buildup": "LONG BUILD-UP", "source": "INDstocks", "scope": "futures"}
    rep = E.data_report([{**_row("TCS", fut=fut), "futures_unscored": True}, _row("LT", sec=None), _row("MIDCPNIFTY")], {"regime": None, "sector_source": "INDstocks"}, False)
    assert rep["sources"]["futures OI"] == {"INDstocks": 1, "missing": 1}      # the index has no futures OI by design
    assert rep["sources"]["option data"] == {"INDstocks": 3}
    assert rep["missing"] == ["market trend", "results calendar", "futures OI for 1 of 2 stocks", "sector move for 1 of 3 stocks",
                              "futures OI from INDstocks not scored (unreliable in the days before expiry)"]
    assert not any("not scored" in m for m in E.data_report([_row("TCS", fut=fut)], {"regime": "UPTREND"}, True)["missing"])


def test_no_pick_message_tells_missing_data_from_a_quiet_day():
    st = {"stocks": [{"confidence": 37}], "data": {"missing": ["market trend", "futures OI for 33 of 33 stocks"]}}
    assert S.no_pick_note(st) == ("No picks, and data was missing: market trend, futures OI for 33 of 33 stocks. "
                                  "Best score 37, needs 60. Do not read this as a quiet market.")
    st["data"]["missing"] = []
    assert S.no_pick_note(st) == "No picks: all data arrived, best score 37, needs 60."


def test_journal_reason_names_the_backup_source():
    r = {"symbol": "TCS", "lot": 100, "confidence": 61, "expiry": "2027-01-25", "days_to_expiry": 30, "notes": ["below EMA20"],
         "oi_notes": [], "backup": ["futures OI", "option data"],
         "strike": {"pick": {"scrip_code": "NFO_1", "premium": 10, "type": "PE", "custom": "TCS"}}}
    assert "INDstocks used for futures OI, option data" in E.journal_pick(r)["reason"]


# ---- market trend retry
class FakeEngine:
    def __init__(self, regimes):
        self.regimes, self.runs, self.state = list(regimes), 0, {}

    def refresh(self, wait=False):
        self.runs += 1
        self.state = {"status": "done", "context": {"regime": self.regimes.pop(0)}, "stocks": []}


def at(h, m, s=0):
    return datetime.datetime(2026, 12, 24, h, m, s, tzinfo=E.IST)


def _service(monkeypatch, regimes, trend):
    eng, sent, trend = FakeEngine(regimes), [], iter(trend)
    monkeypatch.setattr(S, "ENGINE", eng)
    monkeypatch.setattr(S, "send_picks", lambda st: sent.append(st["context"]["regime"]) or [])
    monkeypatch.setattr(S, "regime_now", lambda: next(trend))
    return eng, sent


def test_missing_trend_is_retried_every_minute_then_the_research_runs_again(monkeypatch):
    eng, sent = _service(monkeypatch, [None, "DOWNTREND"], [None, "DOWNTREND"])
    mem = {}
    S.LAST_SENT["note"] = "yesterday"
    S.step(at(10, 30), mem)
    assert not sent and "trend missing" in S.LAST_SENT["status"] and S.LAST_SENT["note"] == ""    # not yesterday's note
    S.step(at(10, 30, 30), mem)     # under a minute: not asked again
    S.step(at(10, 31, 5), mem)      # still missing
    assert eng.runs == 1 and not sent
    S.step(at(10, 32, 10), mem)
    assert eng.runs == 2 and sent == ["DOWNTREND"]


def test_picks_go_out_after_15_minutes_even_without_a_trend(monkeypatch):
    eng, sent = _service(monkeypatch, [None, None], [None] * 40)
    mem = {}
    for m in range(30, 50):
        S.step(at(10, m), mem)
    assert eng.runs == 2 and sent == [None] and mem["picks"] == "2026-12-24"


def test_a_trend_that_comes_back_choppy_still_holds(monkeypatch):
    eng, sent = _service(monkeypatch, [None], ["CHOPPY"] * 3)
    mem = {}
    S.step(at(10, 30), mem); S.step(at(10, 32), mem); S.step(at(10, 46), mem); S.step(at(10, 52), mem)
    assert not sent and "held" in S.LAST_SENT["status"]


# ---- contract list and daily saving
def test_stock_futures_are_read_from_the_brokers_contract_list(tmp_path):
    from src.feeds.option_quote_provider import IndstocksQuoteProvider as P
    f = tmp_path / "i.csv"
    f.write_text("EXCH,SECURITY_ID,INSTRUMENT_NAME,TRADING_SYMBOL,LOT_UNITS,EXPIRY_DATE,STRIKE_PRICE,OPTION_TYPE,UNDERLYING_SCRIP_NAME\n"
                 "NSE,55,FUTSTK,BAJAJ-AUTO-Jan2027-FUT,75,01/25/2027 14:00,-0.01,XX,2\n"
                 "NSE,54,FUTSTK,BAJAJ-AUTO-Dec2026-FUT,75,12/29/2026 14:00,-0.01,XX,2\n")
    p = P.__new__(P)
    p._instruments_cache, p._instruments_by_symbol = {}, {}
    saved = P._stock_futures, P._index_futures
    try:
        p._parse_instruments_csv(f)
        assert [(x["scrip_code"], x["expiry"]) for x in P._stock_futures["BAJAJ-AUTO"]] == [("NFO_54", "2026-12-29"), ("NFO_55", "2027-01-25")]
    finally:
        P._stock_futures, P._index_futures = saved


def test_daily_item_keeps_the_brokers_futures_oi_per_expiry():
    it = H.item("TCS", TODAY, "2026-12-29", {}, {}, {}, {"2026-12-29": 5.0})
    assert it["data"]["futures_oi_by_expiry"] == {"2026-12-29": 5.0}


def test_the_brokers_change_is_read_as_a_percentage():
    assert round(E.oi_before(1364925, 79.53)) == 760277
    assert E.oi_before(100, None) == 100 and E.oi_before(100, -100) == 100


def test_a_saved_zero_is_a_missing_quote_not_new_positions(eng, monkeypatch):
    exp = NEAR.isoformat()
    eng._contracts_cache = {"RELIANCE": {"rows": [{"expiry": exp, "strike": 1230.0, "opt_type": t, "scrip_code": f"NFO_9{t}"} for t in ("CE", "PE")]}}
    monkeypatch.setitem(QUOTES, "NSE_1", {"live_price": 1235.0})
    monkeypatch.setitem(QUOTES, "NFO_9CE", {"live_price": 5, "open_interest": 900})
    monkeypatch.setitem(QUOTES, "NFO_9PE", {"live_price": 5, "open_interest": 50})
    monkeypatch.setattr(eng, "previous_oi", lambda s, e: {1230.0: {"ce": 0.0, "pe": 40.0}})
    ch = eng.chain("RELIANCE", exp)
    assert ch["doi_known"] and ch["ce_doi"] == 0 and ch["pe_doi"] == 10


def test_index_names_are_listed_when_a_sector_is_not_found(eng):
    eng.sectors_from_broker()
    assert "NIFTYINFRA" in eng.diag["index_names"]


def test_futures_oi_of_each_expiry_can_be_checked_against_nse(eng):
    assert eng.futures("RELIANCE")["by_expiry"] == {NEAR.isoformat(): [950, -5.0], NEXT.isoformat(): [600, 20.0]}
