"""GIFT Nifty, S&P 500, Brent crude and USD/INR for the Trading Desk. For display only."""

import time
from typing import Any, Dict, Optional

import requests

from src.btst.engine import NSE_HEADERS, NSEClient

TV_URL = "https://scanner.tradingview.com/global/scan"
TV = {"SP:SPX": ("sp500", "S&P 500"), "TVC:UKOIL": ("brent", "Brent crude"), "FX_IDC:USDINR": ("usdinr", "USD/INR")}
ORDER = ("gift", "sp500", "brent", "usdinr")
KEEP_SECONDS = 300
_cache: Dict[str, Any] = {"at": 0.0, "items": {}}


def parse_tv(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for row in payload.get("data") or []:
        known, d = TV.get(row.get("s")), row.get("d") or []
        if known and len(d) >= 2 and d[0] and d[1] is not None:
            out[known[0]] = {"name": known[1], "price": round(float(d[0]), 2), "change_pct": round(float(d[1]), 2)}
    return out


def parse_gift(payload: Any) -> Optional[Dict[str, float]]:
    g = (payload or {}).get("giftnifty") or {}
    try:
        return {"price": float(g["LASTPRICE"]), "change_pct": float(g["PERCHANGE"])}
    except (KeyError, TypeError, ValueError):
        return None


def _fetch() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    gift = parse_gift(NSEClient().get("/api/marketStatus"))
    if gift:
        out["gift"] = {"name": "GIFT Nifty", **gift}
    try:
        r = requests.post(TV_URL, json={"symbols": {"tickers": list(TV)}, "columns": ["close", "change"]},
                          headers=NSE_HEADERS, timeout=10)
        r.raise_for_status()
        out.update(parse_tv(r.json()))
    except (requests.RequestException, ValueError, TypeError):
        pass
    return out


def snapshot() -> Dict[str, Any]:
    now = time.time()
    if now - _cache["at"] > KEEP_SECONDS or len(_cache["items"]) < len(ORDER):
        fresh = _fetch()
        for k, v in fresh.items():
            _cache["items"][k] = {**v, "at": int(now)}
        if fresh:
            _cache["at"] = now
    return {"items": [_cache["items"][k] for k in ORDER if k in _cache["items"]]}
