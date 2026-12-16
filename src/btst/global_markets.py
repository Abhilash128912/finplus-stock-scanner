"""GIFT Nifty for the Trading Desk, from NSE. For display only.
(S&P 500, Brent and USD/INR are read by the Desk in the browser: their source refuses requests from this server.)"""

import time
from typing import Any, Dict, Optional

from src.btst.engine import NSEClient

KEEP_SECONDS = 300
_cache: Dict[str, Any] = {"tried": 0.0, "item": None}


def parse_gift(payload: Any) -> Optional[Dict[str, float]]:
    g = (payload or {}).get("giftnifty") or {}
    try:
        return {"price": float(g["LASTPRICE"]), "change_pct": float(g["PERCHANGE"])}
    except (KeyError, TypeError, ValueError):
        return None


def snapshot() -> Dict[str, Any]:
    now = time.time()
    if now - _cache["tried"] > (KEEP_SECONDS if _cache["item"] else 30):
        _cache["tried"] = now
        gift = parse_gift(NSEClient().get("/api/marketStatus"))
        if gift:
            _cache["item"] = {"name": "GIFT Nifty", **gift, "at": int(now)}
    return {"items": [_cache["item"]] if _cache["item"] else []}
