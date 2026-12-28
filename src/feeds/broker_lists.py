"""Keeps lot sizes and share codes current from the broker's own lists.

The saved files in this app (config/fo_mktlots.csv, equity_instruments.csv) only cover the start: NSE refuses the
server, so without this the app went on with lots of 26 Nov and share codes of 8 Nov 2026.
"""
from __future__ import annotations

import csv
import datetime
import os
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

import requests

from src.utils.time_and_logger import setup_logger

logger = setup_logger("BrokerLists")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
BASE = "https://api.indstocks.com"
MIN_SHARES = 1500          # fewer than this is a broken download, not a list
STATE: Dict[str, Any] = {"codes_on": None, "codes_added": 0, "lots_on": None, "lots_changed": {}}


def share_codes(lines: Iterable[str]) -> Dict[str, str]:
    """{symbol: "NSE_<id>"} for NSE EQ shares."""
    out: Dict[str, str] = {}
    for r in csv.DictReader(lines):
        if (r.get("EXCH") or "").strip() == "NSE" and (r.get("SEGMENT") or "").strip() == "E" and (r.get("SERIES") or "").strip() == "EQ":
            sym, sid = (r.get("TRADING_SYMBOL") or "").strip().upper(), (r.get("SECURITY_ID") or "").strip()
            if sym and sid:
                out.setdefault(sym, f"NSE_{sid}")
    return out


def add_codes(registry: Dict[str, str], codes: Dict[str, str]) -> int:
    """Adds shares the app does not know. Known codes are left alone; a difference is only reported."""
    if len(codes) < MIN_SHARES:
        logger.warning("Broker share list has only %d shares: not used", len(codes))
        return 0
    differ = [s for s, c in codes.items() if str(registry.get(s, c)).startswith("NSE_") and registry.get(s, c) != c]
    if differ:
        logger.warning("Share codes differ from the broker's list: %s", ", ".join(sorted(differ)[:20]))
    fresh = {s: c for s, c in codes.items() if s not in registry}
    registry.update(fresh)
    return len(fresh)


def nearest_lots(by_symbol: Dict[str, List[Dict[str, Any]]], today: datetime.date) -> Dict[str, int]:
    """{symbol: lot size of the nearest contract that has not expired}."""
    out: Dict[str, int] = {}
    for sym, items in by_symbol.items():
        live = [(str(i.get("expiry")), int(i.get("lot_units") or 0)) for i in items
                if str(i.get("expiry") or "") >= today.isoformat() and int(i.get("lot_units") or 0) > 0]
        if live:
            out[sym] = min(live)[1]
    return out


def apply_lots(universe: List[Dict[str, Any]], lots: Dict[str, int]) -> Dict[str, List[int]]:
    """Corrects the lot size of every option instrument in place. Returns {symbol: [old, new]}."""
    changed: Dict[str, List[int]] = {}
    for it in universe:
        if it.get("category") not in ("STOCK_OPTIONS", "INDEX_OPTIONS"):
            continue
        new = lots.get(it.get("symbol"))
        if new and new != it.get("lot_size"):
            changed[it["symbol"]] = [it.get("lot_size"), new]
            it["lot_size"] = new
    return changed


def refresh(scheduler: Any, now: Optional[datetime.datetime] = None) -> None:
    now = now or datetime.datetime.now(IST)
    day = now.date().isoformat()
    feeds = {id(f): f for f in (scheduler.indmoney_feed, scheduler.feed.indmoney_feed) if f is not None}
    if STATE["codes_on"] != day:
        feed = next((f for f in feeds.values() if f.auth_client), None)
        if feed:
            with requests.get(BASE + "/market/instruments", params={"source": "equity"},
                              headers=feed.auth_client.get_auth_headers(), timeout=60, stream=True) as r:
                if r.status_code == 200:
                    r.encoding = "utf-8"
                    codes = share_codes(x for x in r.iter_lines(chunk_size=65536, decode_unicode=True) if x)
                    added = max(add_codes(f.scrip_registry, codes) for f in feeds.values())
                    if len(codes) >= MIN_SHARES:
                        STATE.update(codes_on=day, codes_added=added)
                        logger.info("Share codes checked with the broker: %d shares, %d new", len(codes), added)
                else:
                    logger.warning("Broker share list: HTTP %s", r.status_code)
    if STATE["lots_on"] != day:
        from src.feeds.option_quote_provider import IndstocksQuoteProvider
        p = IndstocksQuoteProvider()
        p._ensure_instruments_loaded()
        lots = nearest_lots(p._instruments_by_symbol, now.date())
        if len(lots) >= 100:
            changed = apply_lots(scheduler.feed.get_fno_universe(), lots)
            STATE.update(lots_on=day, lots_changed=changed)
            logger.info("Lot sizes checked with the broker: %d underlyings, changed: %s", len(lots), changed or "none")


def _loop(scheduler: Any) -> None:
    time.sleep(90)             # let the start-up and the first scan pass
    while True:
        try:
            refresh(scheduler)
        except Exception as exc:
            logger.warning("Broker lists not refreshed, will retry: %s: %s", type(exc).__name__, exc)
        done = STATE["codes_on"] == STATE["lots_on"] == datetime.datetime.now(IST).date().isoformat()
        time.sleep(1800 if done else 300)


def start(scheduler: Any) -> None:
    if "PYTEST_CURRENT_TEST" in os.environ or os.getenv("FINPLUS_ENV") == "test":
        return
    threading.Thread(target=_loop, args=(scheduler,), daemon=True, name="broker-lists").start()
