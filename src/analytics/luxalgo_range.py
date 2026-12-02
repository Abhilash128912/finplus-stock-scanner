"""
LuxAlgo "Range Detector" - same rules as the TradingView indicator (defaults: length 20, mult 1.0, ATR 500).

    atr  = ta.atr(atrLen) * mult            (Pine RMA, seeded with the SMA of the first atrLen values)
    ma   = ta.sma(close, length)
    count = closes in the last `length` bars further than atr from ma
    count == 0 and was not 0 on the previous bar -> new range:
        if it overlaps the previous box (n - length <= box right): widen it  top = max(ma+atr, top), bottom = min(ma-atr, bottom)
        else: new box  top = ma+atr, bottom = ma-atr, left = n - length
    count == 0 (still inside) -> extend the box right edge to n

A box is "live" (tradable) while the range is still forming or for `break_window` bars after it ended.
Shared by the stock scanner, the Delta crypto scanner and the MCX commodity radar.
"""

from __future__ import annotations

from typing import Any, Dict, Sequence

import numpy as np


def pine_rma(values: np.ndarray, length: int) -> np.ndarray:
    out = np.full(len(values), np.nan)
    if length <= 0 or len(values) < length:
        return out
    out[length - 1] = float(np.mean(values[:length]))
    for i in range(length, len(values)):
        out[i] = (out[i - 1] * (length - 1) + values[i]) / length
    return out


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    prev = np.concatenate([[close[0]], close[:-1]])
    return np.maximum.reduce([high - low, np.abs(high - prev), np.abs(low - prev)])


def detect(high: Sequence[float], low: Sequence[float], close: Sequence[float], length: int = 20,
           mult: float = 1.0, atr_len: int = 500, break_window: int = 5, min_atr_len: int = 14) -> Dict[str, Any]:
    """Runs the indicator over closed bars. ATR uses the full atr_len when history allows,
    otherwise the longest length the bars support (reported as atr_len_used)."""
    h, l, c = (np.asarray(x, dtype=float) for x in (high, low, close))
    n_bars = len(c)
    res: Dict[str, Any] = {"has_box": False, "live": False, "top": None, "bottom": None, "mid": None,
                           "left": None, "right": None, "age_bars": None, "coiling": False,
                           "atr": None, "atr_len_used": 0, "bars": n_bars}
    eff = max(min_atr_len, min(atr_len, n_bars - length - 2))
    if n_bars < length + min_atr_len + 2:
        return res
    atr = pine_rma(true_range(h, l, c), eff) * mult
    ma = np.convolve(c, np.ones(length) / length, mode="full")[:n_bars]
    ma[:length - 1] = np.nan
    top = bottom = np.nan
    left = right = -1
    prev_count = 1
    count = 1
    from numpy.lib.stride_tricks import sliding_window_view
    wmax = np.full(n_bars, np.nan)
    wmin = np.full(n_bars, np.nan)
    w = sliding_window_view(c, length)
    wmax[length - 1:], wmin[length - 1:] = w.max(axis=1), w.min(axis=1)
    with np.errstate(invalid="ignore"):
        inside = ((wmax - ma) <= atr) & ((ma - wmin) <= atr)  # all closes in the window within ATR of the mean
    for n in range(length - 1, n_bars):
        if np.isnan(ma[n]) or np.isnan(atr[n]):
            continue
        count = 0 if inside[n] else 1
        if count == 0 and prev_count != 0:
            if not np.isnan(top) and (n - length) <= right:
                top = max(ma[n] + atr[n], top)
                bottom = min(ma[n] - atr[n], bottom)
            else:
                top, bottom, left = ma[n] + atr[n], ma[n] - atr[n], n - length
            right = n
        elif count == 0:
            right = n
        prev_count = count
    res.update(atr=float(atr[-1]) if not np.isnan(atr[-1]) else None, atr_len_used=int(eff), coiling=(count == 0))
    if not np.isnan(top):
        age = n_bars - 1 - right
        res.update(has_box=True, top=float(top), bottom=float(bottom), mid=float((top + bottom) / 2.0),
                   left=int(max(left, 0)), right=int(right), age_bars=int(age), live=age <= break_window)
    return res
