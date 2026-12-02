"""v2.8 entry rules: live trigger on a fresh base, volume pace, no chasing, no blow-off, runners allowed."""
import numpy as np
import pandas as pd

from src.analytics.range_detector_engine import RangeDetectorEngine


BASE_BARS = 22


def _frame(day_move_pct=0.0, base=100.0, forming_close=None, forming_vol=0.0, forming_range=0.2, minutes_in=5):
    """4 flat days, then today: a move of day_move_pct then a 6-bar tight base; plus a forming bar."""
    now = pd.Timestamp.now(tz="Asia/Kolkata")
    bar_start = now.floor("15min") if now.minute % 15 >= 1 else now.floor("15min")
    bar_start = now - pd.Timedelta(minutes=minutes_in)
    n_prev = 4 * 25
    rows = []
    t0 = bar_start - pd.Timedelta(minutes=15 * (n_prev + 6 + BASE_BARS))
    for i in range(n_prev):
        c = base + np.sin(i / 3.0) * 0.3
        rows.append((c - 0.1, c + 0.3, c - 0.3, c, 1000.0))
    level = base * (1 + day_move_pct / 100.0)
    for i in range(6):  # trend leg into today's level (closes on the 50 EMA's right side)
        c = base + (level - base) * (i + 1) / 6
        rows.append((c - 0.2, c + 0.2, c - 0.3, c, 1500.0))
    for i in range(BASE_BARS):  # tight range at the level (a LuxAlgo range needs 20 bars inside +/-1 ATR)
        c = level + (0.1 if i % 2 else -0.1)
        rows.append((c, level + 0.2, level - 0.2, c, 900.0))
    idx = [t0 + pd.Timedelta(minutes=15 * k) for k in range(len(rows))]
    # put today's bars on today's date
    df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=pd.DatetimeIndex(idx))
    fc = forming_close if forming_close is not None else level
    df.loc[bar_start] = [level, max(fc, level) + forming_range / 2, min(fc, level) - forming_range / 2, fc, forming_vol]
    return df.sort_index(), level


def _eval(df, live):
    eng = RangeDetectorEngine(length=20, mult=1.0, atr_len=50)
    return eng.evaluate_instrument(df, {"symbol": "TEST", "category": "INTRADAY_CASH", "live_ltp": live})


def test_runner_up_8pct_breaking_fresh_base_is_a_trade():
    df, level = _frame(day_move_pct=8.0)
    top = _eval(df, level)["range_box"]["top"]   # LuxAlgo box top (mean + 1 ATR), as on TradingView
    live = top + 0.1
    df.iloc[-1, df.columns.get_loc("High")] = live
    df.iloc[-1, df.columns.get_loc("Close")] = live
    df.iloc[-1, df.columns.get_loc("Volume")] = 1200.0   # 5 of 15 min -> pace well above 1.5x
    r = _eval(df, live)
    assert r["signal_direction"] == 1, r["reason"]
    assert r["stop_level"] and (live - r["stop_level"]) / live * 100 <= 1.2


def test_far_past_the_base_is_not_chased():
    df, level = _frame(day_move_pct=8.0)
    live = level + 6.0
    r = _eval(df, live)
    assert r["signal_direction"] == 0


def test_weak_volume_break_waits():
    df, level = _frame(day_move_pct=1.0)
    live = level + 0.3
    df.iloc[-1, df.columns.get_loc("Volume")] = 50.0
    r = _eval(df, live)
    assert r["signal_direction"] == 0


def test_near_level_without_break_is_watch_only():
    df, level = _frame(day_move_pct=1.0)
    r = _eval(df, level - 0.05)
    assert r["signal_direction"] == 0


def test_blowoff_spike_candle_waits():
    df, level = _frame(day_move_pct=8.0, forming_range=8.0)
    live = level + 0.3
    df.iloc[-1, df.columns.get_loc("Volume")] = 5000.0
    r = _eval(df, live)
    assert r["signal_direction"] == 0


def test_index_breakout_not_blocked_by_missing_volume():
    df, level = _frame(day_move_pct=0.5)
    df["Volume"] = 0.0
    live = level + 0.3
    eng = RangeDetectorEngine(length=20, mult=1.0, atr_len=50)
    r = eng.evaluate_instrument(df, {"symbol": "NIFTY", "category": "INDEX_OPTIONS", "live_ltp": live})
    assert r["signal_direction"] == 1, r["reason"]
