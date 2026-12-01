"""Delta live breakout: box from closed bars, live price trigger, forming-bar volume pace >= 1.2x,
no chasing beyond 0.5 ATR, unknown volume never trades."""
import time

from src.crypto.multi_timeframe_coiling import MultiTimeframeCoilingEngine


def _candles(forming_vol, elapsed=300, n=60, base=100.0, vol=100.0):
    now = int(time.time())
    bar_start = now - elapsed
    out = [{"time": bar_start - (n - i) * 900, "open": base, "high": base + 0.2, "low": base - 0.2,
            "close": base, "volume": vol} for i in range(n)]
    out.append({"time": bar_start, "open": base, "high": base, "low": base, "close": base, "volume": forming_vol})
    return out


def _run(c, ltp):
    return MultiTimeframeCoilingEngine().analyze_symbol("TESTUSD", c, None, ltp_override=ltp)


def _levels():
    r = _run(_candles(100), 100.0)
    return r["box_top"], r.get("atr") or 0.4


def test_live_breakout_with_volume_pace_trades():
    top, _ = _levels()
    r = _run(_candles(60), top + 0.05)   # 60 in 5 of 15 min -> pace 1.8x
    assert r["directive"] == "LONG_BREAKOUT", r.get("reason")


def test_low_volume_pace_does_not_trade():
    top, _ = _levels()
    r = _run(_candles(20), top + 0.05)   # pace 0.6x
    assert r["directive"] != "LONG_BREAKOUT"


def test_chasing_far_beyond_box_does_not_trade():
    top, _ = _levels()
    r = _run(_candles(200), top + 5.0)
    assert r["directive"] != "LONG_BREAKOUT" and "chasing" in r["reason"]


def test_missing_volume_is_unknown_not_normal():
    top, _ = _levels()
    r = _run(_candles(0), top + 0.05)
    assert r["vol_ratio"] is None and r["directive"] != "LONG_BREAKOUT"
