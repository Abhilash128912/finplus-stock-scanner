"""Wires the BTST engine into the scanner: daily research at 10:15 (preview) and 10:30 (paper picks to the Journal).
The backtest showed a 10:30 entry beats buying at the close (Dec 2026)."""
from __future__ import annotations

import datetime
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from src.btst.engine import BTSTEngine, IST, journal_pick

logger = logging.getLogger("btst")
MIN_CONFIDENCE = float(os.getenv("BTST_MIN_CONFIDENCE", 60))
MAX_PICKS = int(os.getenv("BTST_MAX_PICKS", 3))
ENGINE: Optional[BTSTEngine] = None
LAST_SENT: Dict[str, Any] = {}


def build(scheduler) -> BTSTEngine:
    global ENGINE
    feed = scheduler.indmoney_feed

    def headers():
        try:
            return feed.auth_client.get_auth_headers() if feed and feed.auth_client else None
        except Exception:
            return None

    def candles(sym):
        try:
            return scheduler.candle_store.get_candles(sym, "15m", limit=2500)
        except Exception:
            return []

    def instruments() -> List[Dict[str, Any]]:
        from src.feeds.option_quote_provider import IndstocksQuoteProvider
        p = IndstocksQuoteProvider()
        p._ensure_instruments_loaded()
        seen, out = set(), []
        for items in p._instruments_by_symbol.values():
            for it in items:
                if it["scrip_code"] not in seen:
                    seen.add(it["scrip_code"])
                    out.append(it)
        return out

    ENGINE = BTSTEngine(headers, lambda s: feed.resolve_scrip_code(s) if feed else None, candles, instruments)

    def pre_run():
        try:
            from src.btst.engine import UNIVERSE
            scheduler.history.fetch(list(UNIVERSE), lookback_hours=30)  # fresh 15m bars for the first-hour move
        except Exception as exc:
            logger.info("BTST 15m refresh skipped: %s", exc)
    ENGINE.pre_run = pre_run
    return ENGINE


def send_picks(state: Dict[str, Any]) -> List[str]:
    from src.notifications.journal_sender import send_pick
    sent = []
    day = datetime.datetime.now(IST).strftime("%Y-%m-%d")
    for r in state.get("stocks") or []:
        if len(sent) >= MAX_PICKS or r.get("confidence", 0) < MIN_CONFIDENCE:
            break
        pick = journal_pick(r)
        if pick:   # record only: the chosen option's buyer / seller queue goes into the call's note
            from src.btst import book_queue
            hdr = ENGINE.auth_headers() if ENGINE is not None and callable(getattr(ENGINE, "auth_headers", None)) else None
            pick = book_queue.add_to_reason(pick, book_queue.fetch(pick.get("scrip_code"), hdr))
        if pick and send_pick(pick, bar_key="btst " + day):
            sent.append(pick["instrument"])
    LAST_SENT.update({"day": day, "picks": sent})
    logger.info("BTST picks sent: %s", sent or "none (nothing reached the bar)")
    return sent


def _loop() -> None:
    from src.utils.indian_market_calendar import is_nse_holiday
    done: Dict[str, str] = {}
    while True:
        try:
            now = datetime.datetime.now(IST)
            day = now.strftime("%Y-%m-%d")
            hhmm = now.strftime("%H:%M")
            trading = now.weekday() < 5 and not is_nse_holiday(now.date())[0]
            if trading and ENGINE:
                if "10:15" <= hhmm < "10:28" and done.get("preview") != day:
                    done["preview"] = day
                    ENGINE.refresh()
                if "10:30" <= hhmm < "10:45" and done.get("picks") != day:
                    done["picks"] = day
                    ENGINE.refresh(wait=True)
                    if ENGINE.state.get("status") == "done":
                        send_picks(ENGINE.state)
        except Exception:
            logger.exception("BTST loop error")
        time.sleep(30)


def start(scheduler) -> None:
    build(scheduler)
    threading.Thread(target=_loop, daemon=True, name="btst-loop").start()
    logger.info("BTST options engine started (preview 10:15, picks 10:30)")
