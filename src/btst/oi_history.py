"""Daily open interest (OI) of the BTST stocks, saved once after the close in the Journal's cloud database.

Why: the backup option chain (INDstocks) gives today's OI but not the change from yesterday, so fresh option
writing could not be judged on it. Yesterday's figures from the SAME source are saved here and compared.
Render's free disk is wiped on every restart, so the figures live in the Journal, next to the candle archive.
"""
from __future__ import annotations

import datetime
import logging
from typing import Any, Dict, List, Optional

import requests

from src.storage import candle_archive
from src.utils.indian_market_calendar import is_nse_holiday

logger = logging.getLogger("btst.oi")
PATH = "/api/archive/oi"


def previous_market_day(day: datetime.date) -> datetime.date:
    d = day - datetime.timedelta(days=1)
    while d.weekday() >= 5 or is_nse_holiday(d)[0]:
        d -= datetime.timedelta(days=1)
    return d


def item(symbol: str, day: datetime.date, expiry: str, futures: Dict[str, Any], broker_chain: Dict[str, Any],
         nse_chain: Dict[str, Any], futures_oi_by_expiry: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """One stock, one day. strikes = {strike: [call OI, put OI]} and futures_oi_by_expiry come from the backup source
    only, so units always match."""
    strikes = {f"{s['k']:g}": [s["ce"]["oi"], s["pe"]["oi"]] for s in broker_chain.get("strikes") or []}
    keep = ("oi", "oi_chg_pct", "price_chg_pct", "price", "buildup", "scope", "source")
    return {"symbol": symbol, "day": day.isoformat(),
            "data": {"expiry": expiry, "futures": {k: futures.get(k) for k in keep if futures.get(k) is not None},
                     "nse": {k: nse_chain.get(k) for k in ("spot", "pcr", "ce_doi", "pe_doi", "call_wall", "put_wall")},
                     "futures_oi_by_expiry": futures_oi_by_expiry or {}, "strikes": strikes}}


def previous(rows: List[Dict[str, Any]], symbol: str, expiry: str, today: datetime.date) -> Dict[float, Dict[str, float]]:
    """{strike: {"ce": OI, "pe": OI}} of the last market day, same expiry; {} when that day was not saved."""
    want = previous_market_day(today).isoformat()
    for r in rows:
        d = r.get("data") or {}
        if r.get("symbol") == symbol and r.get("day") == want and d.get("expiry") == expiry:
            return {float(k): {"ce": float(v[0]), "pe": float(v[1])} for k, v in (d.get("strikes") or {}).items()}
    return {}


def previous_futures(rows: List[Dict[str, Any]], symbol: str, today: datetime.date) -> Dict[str, float]:
    """{expiry: futures OI} of the last market day from the backup source; {} when it was not saved."""
    want = previous_market_day(today).isoformat()
    for r in rows:
        if r.get("symbol") == symbol and r.get("day") == want:
            return {k: float(v) for k, v in ((r.get("data") or {}).get("futures_oi_by_expiry") or {}).items()}
    return {}


def save(items: List[Dict[str, Any]]) -> int:
    """Returns how many rows the Journal confirmed. Only the cloud scanner writes."""
    if not items or not candle_archive.push_enabled():
        return 0
    url, key = candle_archive._cfg()
    try:
        r = requests.post(url + PATH, json={"items": items}, headers={"Authorization": f"Bearer {key}"}, timeout=60)
        if r.status_code == 200:
            return int(r.json().get("saved") or 0)
        logger.warning("Daily OI not saved: HTTP %s", r.status_code)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Daily OI not saved: %s", type(exc).__name__)
    return 0


def load(day: datetime.date) -> Optional[List[Dict[str, Any]]]:
    """All stocks saved on one day; None when the Journal does not answer."""
    if not candle_archive.enabled():
        return None
    url, key = candle_archive._cfg()
    try:
        r = requests.get(url + PATH, params={"day": day.isoformat()}, headers={"Authorization": f"Bearer {key}"}, timeout=30)
        return (r.json() or {}).get("items") or [] if r.status_code == 200 else None
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Saved OI not read: %s", type(exc).__name__)
        return None
