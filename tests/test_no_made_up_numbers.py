"""A missing figure must read NO DATA. It must never be shown, scored or traded as a real one."""
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _strike(k, vol, oi=1000, ltp=10.0):
    leg = {"ltp": ltp, "oi": oi, "doi": 0, "iv": None, "vol": vol}
    return {"k": k, "ce": dict(leg), "pe": dict(leg)}


def _choose(strikes, side="CE"):
    from src.btst.engine import BTSTEngine
    e = BTSTEngine.__new__(BTSTEngine)
    return e.choose_strike("TCS", {"lot": 100, "rows": []}, {"spot": 100.0, "strikes": strikes}, side, "2027-01-28")


@pytest.mark.parametrize("missing", [None, 0])
@pytest.mark.parametrize("side,k", [("CE", 105), ("PE", 95)])
def test_option_without_volume_is_never_picked(missing, side, k):
    got = _choose([_strike(k, missing)], side)
    assert "pick" not in got and "no trading volume" in got["error"]


def test_untraded_option_is_skipped_for_the_traded_one():
    got = _choose([_strike(105, None), _strike(110, 5)])
    assert got["pick"]["strike"] == 110 and got["pick"]["volume"] == 5


def test_broker_chain_keeps_missing_volume_missing(monkeypatch):
    import src.btst.engine as m
    e = m.BTSTEngine(lambda: {"Authorization": "x"}, lambda s: "NSE_1", lambda s: [], lambda: [])
    e._contracts_cache = {"TCS": {"rows": [
        {"expiry": "2027-01-28", "strike": 105.0, "opt_type": "CE", "scrip_code": "NFO_1"},
        {"expiry": "2027-01-28", "strike": 110.0, "opt_type": "CE", "scrip_code": "NFO_2"}]}}
    quotes = {"NSE_1": {"live_price": 100.0},
              "NFO_1": {"live_price": 9.0, "open_interest": 500, "open_interest_change": 1.0},
              "NFO_2": {"live_price": 8.0, "open_interest": 500, "open_interest_change": 1.0, "volume": 700}}
    monkeypatch.setattr(m.requests, "get", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: {"data": quotes}))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    vols = {s["k"]: s["ce"]["vol"] for s in e.chain_from_broker("TCS", "2027-01-28")["strikes"]}
    assert vols == {105.0: None, 110.0: 700.0}


def test_missing_fundamentals_earn_no_points():
    from src.analytics.multi_horizon_engine import MultiHorizonScorer as S
    lt = S.score_long_term_compounder({})
    assert lt["score"] == 0 and sum("NO DATA" in r for r in lt["reasons"]) == 3
    sw = S.score_swing_stage2({"last_price": 100.0, "ema50": 90.0}, {})
    assert sw["score"] == 35 and "Momentum: NO DATA" in sw["reasons"]


def test_missing_order_flow_and_nifty_earn_no_points():
    from src.analytics.multi_horizon_engine import MultiHorizonScorer as S
    r = {"last_price": 100.0, "pct_change_pdc": 3.0, "range_top": 100.2, "range_bottom": 99.5, "vwap": 99.0, "ema50": 98.0, "rvol": 1.5}
    gap = S.score_intraday_vcp_orderflow(r)
    real = S.score_intraday_vcp_orderflow(r, orderflow_data={"buy_percentage": 70}, nifty_change_pct=0.0)
    assert gap["orderflow_buy_pct"] is None and gap["rs_spread"] is None
    assert real["score"] - gap["score"] == 25


def test_phone_text_says_no_data():
    from src.notifications.ntfy_dispatcher import _spot_text
    assert _spot_text("NIFTY", None, None) == "NIFTY NO DATA"
    assert _spot_text("NIFTY", 25000, None) == "NIFTY 25,000 (change NO DATA)"
    assert _spot_text("NIFTY", 25000, 0.0) == "NIFTY 25,000 (+0.00%)"


def test_feed_state_follows_the_real_feed(monkeypatch):
    import src.api.server as srv
    import src.utils.indian_market_calendar as cal
    monkeypatch.setattr(cal, "is_equity_market_open_ist", lambda *a, **k: (True, ""))
    state = lambda t: (monkeypatch.setattr(srv, "scheduler", SimpleNamespace(indmoney_feed=SimpleNamespace(fetched_at=t))), srv.data_feed_state())[1]
    assert state({})["status"] == "AMBER" and "NO DATA" in state({})["details"]
    assert state({"NIFTY": time.time() - 2 * 3600})["status"] == "RED"
    assert state({"NIFTY": time.time() - 5})["status"] == "GREEN"


def test_missing_change_is_none():
    from src.api.server import _pct_or_none
    assert _pct_or_none(None, None) is None and _pct_or_none(None, 0.0) == 0.0


def test_pages_and_messages_hold_no_fixed_claims():
    page = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
    live = (ROOT / "frontend/live.html").read_text(encoding="utf-8")
    assert "VERIFIED" not in page and "Anti-Circuit Safe" not in page
    assert "pct_change_pdc || 0" not in page and "=60% Win" not in live and "setup_win_pct || 50" not in live
    src = (ROOT / "src/notifications/ntfy_dispatcher.py").read_text(encoding="utf-8")
    assert not re.search(r"24847|25380|theta decay|false-breakout whipsaws|\"0\.77\"|'0\.49'", src)
    assert "100% INDstocks Live" not in (ROOT / "src/api/server.py").read_text(encoding="utf-8")
