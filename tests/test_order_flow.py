import numpy as np
import pandas as pd

from src.analytics import order_flow


def _bars(closes_at, n=8):
    """closes_at: 'high' (buyers) or 'low' (sellers) for the last bars."""
    idx = pd.date_range("2026-12-02 09:15", periods=n, freq="15min", tz="Asia/Kolkata")
    rows = []
    for i in range(n):
        lo, hi = 100 + i * 0.1, 101 + i * 0.1
        c = hi - 0.05 if closes_at == "high" else lo + 0.05
        rows.append((lo + 0.5, hi, lo, c, 1000.0))
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx)


def test_buying_pressure_adds_points_for_long():
    df = _bars("high")
    forming = pd.Series({"Open": 101.6, "High": 102.0, "Low": 101.5, "Close": 101.95, "Volume": 500})
    r = order_flow.analyze(df, forming, 101.95, +1, book={"bid_qty": 5000, "ask_qty": 2000})
    assert r["ok"] and r["points"] >= 10


def test_selling_into_breakout_is_rejected():
    df = _bars("low")
    forming = pd.Series({"Open": 101.6, "High": 102.0, "Low": 101.5, "Close": 101.9, "Volume": 500})
    r = order_flow.analyze(df, forming, 101.9, +1)
    assert not r["ok"] and any("absorption" in x for x in r["reasons"])


def test_rejection_wick_is_rejected():
    df = _bars("high")
    forming = pd.Series({"Open": 101.5, "High": 103.0, "Low": 101.4, "Close": 101.6, "Volume": 500})
    r = order_flow.analyze(df, forming, 101.6, +1)
    assert not r["ok"]


def test_value_area_has_poc_inside():
    va = order_flow.value_area(_bars("high"))
    assert va["val"] <= va["poc"] <= va["vah"]
