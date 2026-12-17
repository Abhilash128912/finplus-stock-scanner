"""Buyer and seller queue (market depth) from a broker full quote, recorded on each call.

Record only: nothing here blocks or changes a trade. The note is added to the call's reason so the
Journal keeps it, and after two weeks winners and losers can be compared.
"""

from __future__ import annotations

from typing import Any, Dict, Optional


def from_quote(q: Optional[Dict[str, Any]], scrip: Optional[str] = None) -> Dict[str, Any]:
    """Total buy / sell quantity over the quoted levels and the best buy / sell price."""
    out: Dict[str, Any] = {"bid_qty": None, "ask_qty": None, "best_bid": None, "best_ask": None}
    try:
        md = (q or {}).get("market_depth") or {}
        if not isinstance(md, dict):
            return out
        depth = ((md.get(str(scrip)) if scrip is not None else None) or md).get("depth") or []

        def side(lvl, name, field):
            s = (lvl or {}).get(name) or {}
            v = s.get(field)
            if v is None and field == "quantity":
                v = s.get("qty")
            return float(v or 0)

        bq = sum(side(l, "buy", "quantity") for l in depth)
        aq = sum(side(l, "sell", "quantity") for l in depth)
        out["bid_qty"], out["ask_qty"] = (bq or None), (aq or None)
        if depth:
            out["best_bid"] = side(depth[0], "buy", "price") or None
            out["best_ask"] = side(depth[0], "sell", "price") or None
    except Exception:
        pass
    return out


def note(book: Optional[Dict[str, Any]]) -> str:
    """One short line, e.g. 'queue: buyers 12,340 vs sellers 9,120 (1.35x), gap 0.05%'."""
    b = book or {}
    bq, aq, bid, ask = b.get("bid_qty"), b.get("ask_qty"), b.get("best_bid"), b.get("best_ask")
    if not bq and not aq:
        return "queue: not given"
    parts = f"queue: buyers {bq or 0:,.0f} vs sellers {aq or 0:,.0f}"
    if bq and aq:
        parts += f" ({bq / aq:.2f}x)"
    if bid and ask and ask >= bid > 0:
        parts += f", gap {100 * (ask - bid) / ((ask + bid) / 2):.2f}%"
    return parts


def add_to_reason(pick: Dict[str, Any], book: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Returns the pick with the queue line added to its reason (never raises, never changes a price)."""
    try:
        reason = str(pick.get("reason") or "")[:400]
        return dict(pick, reason=(reason + " | " if reason else "") + note(book))
    except Exception:
        return pick


def fetch(scrip: Optional[str], headers: Optional[Dict[str, str]]) -> Dict[str, Any]:
    """The chosen option's queue from the broker's full quote (empty when it cannot be read)."""
    if not scrip or not headers:
        return {}
    try:
        import requests
        from src.btst.engine import INDSTOCKS
        r = requests.get(INDSTOCKS + "/market/quotes/full", headers=headers, timeout=6, params={"scrip-codes": scrip})
        if r.status_code != 200:
            return {}
        return from_quote(((r.json() or {}).get("data") or {}).get(str(scrip)) or {}, scrip)
    except Exception:
        return {}
