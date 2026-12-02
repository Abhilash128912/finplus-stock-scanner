"""
Quality score for a trade call (0-100), built from tested results, not guesses.

Replaying the scanner's calls on 13 trading days (16 Nov - 2 Dec 2026, 333 quality stocks, 1,458 calls)
showed what separates winners from losers:
  - time of day: 10:00-12:00 best; after 13:30 clearly worse
  - the stock moving with the trade at least 1% more than the typical stock today (relative strength)
  - most stocks in the market moving the same way (breadth >= 60%)
  - an extreme volume spike (>= 2.5x) was worse, not better
Calls scoring 90+ on this: 60% profitable at a 1R target (vs 44% below 70). The old score had no edge.
Longs were weaker than shorts in this period, so longs lose 10 points until the live scorecard proves them.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

LONG_PENALTY = float(os.getenv("QUALITY_LONG_PENALTY", "10"))


def market_stats(results) -> Dict[str, float]:
    """Typical stock's move since today's open and the share of stocks above their open."""
    moves = []
    for r in results:
        o, px = r.get("day_open"), r.get("last_price")
        if r.get("category") == "INDEX_OPTIONS" or not o or not px:
            continue
        moves.append((float(px) / float(o) - 1.0) * 100.0)
    if len(moves) < 50:
        return {"median_move": 0.0, "share_up": 0.5, "stocks": len(moves)}
    moves.sort()
    return {"median_move": moves[len(moves) // 2], "share_up": sum(1 for m in moves if m > 0) / len(moves),
            "stocks": len(moves)}


def market_stats_from_quotes(quotes: Dict[str, Dict[str, Any]], symbols) -> Dict[str, float]:
    """Same as market_stats, from the live prices of every stock (not only the ones analysed)."""
    rows = []
    for s in symbols:
        q = quotes.get(s) or {}
        try:
            o, px = float(q.get("day_open") or 0), float(q.get("ltp") or 0)
        except (TypeError, ValueError):
            continue
        if o > 0 and px > 0:
            rows.append({"day_open": o, "last_price": px, "category": "INTRADAY_CASH"})
    return market_stats(rows)


def score(r: Dict[str, Any], stats: Dict[str, float], hhmm: str) -> Optional[Dict[str, Any]]:
    d = int(r.get("signal_direction") or 0)
    if d == 0:
        return None
    parts = {"base": 50}
    parts["time"] = 15 if "10:00" <= hhmm < "12:00" else (5 if "12:00" <= hhmm < "13:30" else (-20 if hhmm >= "13:30" else 0))
    with_us = stats["share_up"] if d > 0 else 1.0 - stats["share_up"]
    parts["market"] = 20 if with_us >= 0.7 else (15 if with_us >= 0.6 else (-15 if with_us < 0.4 else 0))
    o, px = r.get("day_open"), r.get("last_price")
    if r.get("category") == "INDEX_OPTIONS" or not o or not px:
        rel = None
        parts["strength"] = 15 if with_us >= 0.6 else 0   # an index moves with the market by definition
    else:
        rel = d * ((float(px) / float(o) - 1.0) * 100.0 - stats["median_move"])
        parts["strength"] = 20 if rel >= 2 else (15 if rel >= 1 else (-15 if rel < 0 else 0))
    if float(r.get("vol_pace") or 0) >= 2.5:
        parts["volume_spike"] = -10
    if d > 0 and LONG_PENALTY:
        parts["long_unproven"] = -LONG_PENALTY
    total = max(0, min(100, sum(parts.values())))
    return {"score": total, "parts": parts, "relative_strength": None if rel is None else round(rel, 2),
            "market_with_us": round(with_us, 2)}
