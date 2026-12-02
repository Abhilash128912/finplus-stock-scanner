"""
Watch list: which stocks get the full (slow) analysis on this scan.

Every scan already fetches live prices for all stocks in one broker call. From those prices the stocks are
ranked by how much stronger (for longs) or weaker (for shorts) than the typical stock they are moving today,
helped a little by volume pace. The top WATCH_LIST_SIZE (default 150, half long-side, half short-side) are
analysed, plus every "mover" (2% or more away from the typical stock), every index, and every stock that is
already in a trade or waiting for confirmation. Candles are still saved for every stock, so any stock can
join with full history at any scan.

Replay test (13 days, 1,458 calls): with 150 stocks re-ranked each scan, 100% of the 90+ calls (phone) and
73% of the 70-89 calls were kept. If prices are missing for most stocks, everything is analysed (fail-open).
"""
from __future__ import annotations

import os
from typing import Any, Dict, Iterable, Optional, Set

WATCH_LIST_SIZE = int(os.getenv("WATCH_LIST_SIZE", "150"))
MOVER_PCT = 2.0
ALWAYS_CATEGORIES = ("INDEX_OPTIONS",)


def _move(q: Dict[str, Any], before_0930: bool) -> Optional[float]:
    try:
        ltp = float(q.get("ltp") or 0)
        ref = float(q.get("prev_close") if before_0930 else q.get("day_open") or 0)
        return (ltp / ref - 1.0) * 100.0 if ltp > 0 and ref > 0 else None
    except (TypeError, ValueError):
        return None


def build(universe: Iterable[Dict[str, Any]], quotes: Dict[str, Dict[str, Any]], hhmm: str,
          keep: Iterable[str] = (), avg_volume: Optional[Dict[str, float]] = None,
          session_fraction: float = 1.0, size: int = WATCH_LIST_SIZE) -> Dict[str, Any]:
    items = list(universe)
    stock_syms = {i.get("symbol") for i in items if i.get("category") not in ALWAYS_CATEGORIES and i.get("symbol")}
    always = {i.get("symbol") for i in items if i.get("category") in ALWAYS_CATEGORIES} | set(keep)
    before = hhmm < "09:30"
    moves = {s: m for s in stock_syms if (m := _move(quotes.get(s) or {}, before)) is not None}
    if len(moves) < max(50, len(stock_syms) // 3):
        return {"symbols": None, "reason": f"prices for only {len(moves)} of {len(stock_syms)} stocks - analysing all"}
    ordered = sorted(moves.values())
    median = ordered[len(ordered) // 2]
    rel = {s: m - median for s, m in moves.items()}

    def pace(s: str) -> float:
        if not avg_volume or not avg_volume.get(s) or session_fraction <= 0:
            return 1.0
        v = float((quotes.get(s) or {}).get("volume") or 0)
        return min(3.0, v / (avg_volume[s] * session_fraction))

    half = max(1, size // 2)
    longs = sorted(rel, key=lambda s: rel[s] + 0.5 * pace(s), reverse=True)[:half]
    shorts = sorted(rel, key=lambda s: -rel[s] + 0.5 * pace(s), reverse=True)[:half]
    movers = {s for s, r in rel.items() if abs(r) >= MOVER_PCT}
    chosen = set(longs) | set(shorts) | movers | (always & (stock_syms | always))
    return {"symbols": chosen | always, "median_move": round(median, 2), "longs": longs, "shorts": shorts,
            "movers": sorted(movers), "stocks_ranked": len(rel),
            "reason": f"{len(chosen | always)} of {len(stock_syms) + len(always)} analysed"}


def session_fraction(hhmm: str) -> float:
    h, m = int(hhmm[:2]), int(hhmm[3:5])
    mins = (h * 60 + m) - (9 * 60 + 15)
    return max(0.02, min(1.0, mins / 375.0))
