"""Upcoming company results from the NSE event calendar, for the Trading Desk's events line."""

import datetime
import time
from typing import Any, Dict, List

from src.btst.engine import IST, NSEClient

_cache: Dict[str, Any] = {"at": 0.0, "items": None}
KEEP_SECONDS = 6 * 3600


def parse(rows: List[Dict[str, Any]], today: datetime.date, days: int = 10) -> List[Dict[str, str]]:
    out = {}
    for r in rows:
        sym = str(r.get("symbol") or "").upper()
        if not sym or "result" not in str(r.get("purpose") or "").lower():
            continue
        try:
            d = datetime.datetime.strptime(str(r.get("date") or "")[:11], "%d-%b-%Y").date()
        except ValueError:
            continue
        if 0 <= (d - today).days <= days:
            out[(sym, d)] = {"symbol": sym, "date": d.isoformat()}
    return sorted(out.values(), key=lambda x: (x["date"], x["symbol"]))


def upcoming() -> Dict[str, Any]:
    now = time.time()
    if _cache["items"] is None or now - _cache["at"] > KEEP_SECONDS:
        data = NSEClient().get("/api/event-calendar")
        rows = data if isinstance(data, list) else (data or {}).get("data")
        if rows:
            _cache.update(at=now, items=rows)
    if _cache["items"] is None:
        return {"ok": False, "items": []}
    return {"ok": True, "items": parse(_cache["items"], datetime.datetime.now(IST).date())}
