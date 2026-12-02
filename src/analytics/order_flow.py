"""
FinPlus+ Scanner - order flow filter for range breakouts.

Built from what the broker gives us: 15-minute OHLCV bars, the live price and (when the quote carries it)
the order book. No tick data, so buying vs selling is estimated per bar from where it closed in its range:

    bar delta  = volume x close-location   (close-location: +1 closed at the high, -1 at the low)

Checks for a LONG breakout (mirror for SHORT):
  1. Recent delta      last 4 closed bars: net buying (delta / volume >= +0.15)            +5 pts
                       net selling (<= -0.15) while breaking out = absorption -> REJECT
  2. Trigger candle    live price in the upper part of the forming bar (close-location >= 0)
                       closing low in its own bar (<= -0.2) = sellers hitting the breakout -> REJECT
  3. Rejection wick    upper wick > 60% of the forming bar's range -> REJECT (supply above)
  4. Value area        today's volume profile: price above the value-area high = accepted
                       above value                                                         +5 pts
  5. Order book        bid quantity >= 1.3 x ask quantity (top levels)                     +5 pts
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

RECENT_BARS = 4
DELTA_GOOD = 0.15
DELTA_BAD = -0.15
TRIGGER_CLV_BAD = -0.2
REJECTION_WICK = 0.6
VALUE_AREA = 0.70
PROFILE_BINS = 40
BOOK_RATIO = 1.3


def clv(h: float, l: float, c: float) -> float:
    rng = h - l
    return 0.0 if rng <= 0 else ((c - l) - (h - c)) / rng


def bar_delta(df: pd.DataFrame) -> pd.Series:
    h, l, c, v = df["High"].values, df["Low"].values, df["Close"].values, df["Volume"].values
    rng = h - l
    loc = np.where(rng > 0, ((c - l) - (h - c)) / np.where(rng > 0, rng, 1), 0.0)
    return pd.Series(loc * v, index=df.index)


def value_area(today: pd.DataFrame) -> Optional[Dict[str, float]]:
    """Today's volume profile from 15m bars (each bar's volume spread evenly over its high-low)."""
    if today.empty or float(today["Volume"].sum()) <= 0:
        return None
    lo, hi = float(today["Low"].min()), float(today["High"].max())
    if hi <= lo:
        return None
    edges = np.linspace(lo, hi, PROFILE_BINS + 1)
    prof = np.zeros(PROFILE_BINS)
    for h, l, v in zip(today["High"].values, today["Low"].values, today["Volume"].values):
        a = np.searchsorted(edges, l, side="right") - 1
        b = np.searchsorted(edges, h, side="left")
        a = min(max(0, a), PROFILE_BINS - 1)   # a bar at the day's high went past the last bin and its volume was lost
        b = min(PROFILE_BINS, max(b, a + 1))
        prof[a:b] += v / (b - a)
    poc = int(np.argmax(prof))
    total, take = prof.sum(), prof[poc]
    lo_i, hi_i = poc, poc
    while take < VALUE_AREA * total and (lo_i > 0 or hi_i < PROFILE_BINS - 1):
        down = prof[lo_i - 1] if lo_i > 0 else -1
        up = prof[hi_i + 1] if hi_i < PROFILE_BINS - 1 else -1
        if up >= down:
            hi_i += 1
            take += prof[hi_i]
        else:
            lo_i -= 1
            take += prof[lo_i]
    mid = (edges[:-1] + edges[1:]) / 2
    return {"poc": round(float(mid[poc]), 2), "vah": round(float(edges[hi_i + 1]), 2), "val": round(float(edges[lo_i]), 2)}


def analyze(closed_df: pd.DataFrame, forming_row: Optional[pd.Series], live_px: float, direction: int,
            book: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """direction: +1 long breakout, -1 short breakdown. Returns {ok, points, reasons, details}."""
    out: Dict[str, Any] = {"ok": True, "points": 0, "reasons": [], "details": {}}
    d = 1 if direction > 0 else -1
    if closed_df.empty:
        return out

    # 1. Recent delta (last closed bars)
    recent = closed_df.iloc[-RECENT_BARS:]
    vol = float(recent["Volume"].sum())
    if vol > 0:
        ratio = float(bar_delta(recent).sum()) / vol
        out["details"]["recent_delta"] = round(ratio, 2)
        if d * ratio >= DELTA_GOOD:
            out["points"] += 5
            out["reasons"].append(f"{'buyers' if d > 0 else 'sellers'} in control last {RECENT_BARS} bars")
        elif d * ratio <= DELTA_BAD:
            out["ok"] = False
            out["reasons"].append(f"{'selling' if d > 0 else 'buying'} pressure into the {'breakout' if d > 0 else 'breakdown'} (absorption)")

    # 2-3. Trigger candle: where the live price sits in the forming bar, and the wick against us
    if forming_row is not None and live_px > 0:
        h = max(float(forming_row["High"]), live_px)
        l = min(float(forming_row["Low"]), live_px)
        o = float(forming_row["Open"])
        loc = clv(h, l, live_px)
        out["details"]["trigger_clv"] = round(loc, 2)
        if d * loc <= TRIGGER_CLV_BAD:
            out["ok"] = False
            out["reasons"].append("price closing weak inside the trigger candle")
        rng = h - l
        if rng > 0:
            wick = (h - max(o, live_px)) if d > 0 else (min(o, live_px) - l)
            out["details"]["against_wick"] = round(wick / rng, 2)
            if wick / rng > REJECTION_WICK:
                out["ok"] = False
                out["reasons"].append(f"long {'upper' if d > 0 else 'lower'} wick: rejected at the level")

    # 4. Value area of today's volume profile
    try:
        idx = pd.to_datetime(closed_df.index)
        today = closed_df[idx.date == idx[-1].date()]
        va = value_area(today)
    except Exception:
        va = None
    if va:
        out["details"]["value_area"] = va
        if (d > 0 and live_px > va["vah"]) or (d < 0 and live_px < va["val"]):
            out["points"] += 5
            out["reasons"].append("accepted outside today's value area")

    # 5. Order book imbalance (only when the quote carried market depth)
    if book and book.get("bid_qty") and book.get("ask_qty"):
        bq, aq = float(book["bid_qty"]), float(book["ask_qty"])
        out["details"]["book_bid_ask"] = round(bq / aq, 2)
        if (d > 0 and bq >= BOOK_RATIO * aq) or (d < 0 and aq >= BOOK_RATIO * bq):
            out["points"] += 5
            out["reasons"].append(f"order book {'bids' if d > 0 else 'offers'} heavier ({bq / aq:.2f}x)")
    return out
