"""Delta breakout quality: closed candles only, real volume >= 1.2x, unknown volume never trades."""
import time

from src.crypto.multi_timeframe_coiling import MultiTimeframeCoilingEngine


def _candles(last_close, last_vol, n=60, base=100.0, vol=100.0, forming=True):
    now = int(time.time())
    start = now - (n + 1) * 900
    out = []
    for i in range(n):
        out.append({"time": start + i * 900, "open": base, "high": base + 0.2, "low": base - 0.2, "close": base, "volume": vol})
    out.append({"time": start + n * 900, "open": base, "high": last_close + 0.1, "low": base, "close": last_close, "volume": last_vol})
    if forming:  # still-forming bar must be ignored
        out.append({"time": now - 60, "open": last_close, "high": last_close, "low": last_close, "close": last_close, "volume": 1})
    return out


def _run(c, ltp):
    return MultiTimeframeCoilingEngine().analyze_symbol("TESTUSD", c, None, ltp_override=ltp)


def test_low_volume_breakout_does_not_trade():
    r = _run(_candles(101.5, 50), 101.6)
    assert r["directive"] != "LONG_BREAKOUT"


def test_strong_volume_closed_breakout_trades():
    r = _run(_candles(101.5, 300), 101.6)
    assert r["directive"] == "LONG_BREAKOUT", r.get("reason")


def test_missing_volume_is_unknown_not_normal():
    r = _run(_candles(101.5, 0, vol=0), 101.6)
    assert r["vol_ratio"] is None
    assert r["directive"] != "LONG_BREAKOUT"


def test_live_spike_without_closed_breakout_does_not_trade():
    r = _run(_candles(100.0, 300), 102.0)
    assert r["directive"] != "LONG_BREAKOUT"
