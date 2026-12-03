"""Swing (cash delivery) service: hourly scans 10:15-15:15, one suggestion a day at 15:15 to the Journal."""
from __future__ import annotations

import datetime
import logging
import threading
import time
from typing import Any, Dict, Optional

from src.swing.engine import BT, IST, MIN_SCORE, SwingEngine, backtest, journal_pick

logger = logging.getLogger("swing")
ENGINE: Optional[SwingEngine] = None
LAST_SENT: Dict[str, Any] = {}
SCAN_TIMES = ("10:15", "11:15", "12:15", "13:15", "14:15", "15:15")


def build(scheduler) -> SwingEngine:
    global ENGINE
    feed = scheduler.indmoney_feed

    def headers():
        try:
            return feed.auth_client.get_auth_headers() if feed and feed.auth_client else None
        except Exception:
            return None

    def universe():
        try:
            return sorted({str(i["symbol"]).upper() for i in scheduler.feed.get_all_universe_items()
                           if i.get("category") == "INTRADAY_CASH"})
        except Exception:
            return []

    ENGINE = SwingEngine(headers, universe, lambda s: feed.resolve_scrip_code(s) if feed else None,
                         lambda syms: feed.fetch_batch_quotes(syms) if feed else {})
    return ENGINE


def send_best(state: Dict[str, Any]) -> Optional[str]:
    from src.notifications.journal_sender import send_pick
    day = datetime.datetime.now(IST).strftime("%Y-%m-%d")
    # Backtest (Oct 2025-Dec 2026): picks only paid when Nifty was above its EMA50
    best = None if state.get("nifty_above_ema50") is False else next(
        (c for c in state.get("candidates") or [] if c.get("score", 0) >= MIN_SCORE), None)
    sent = None
    if best and send_pick(journal_pick(best), bar_key="swing " + day):
        sent = best["symbol"]
    LAST_SENT.update({"day": day, "pick": sent})
    logger.info("Swing pick of the day: %s", sent or "none (no setup scored 70+)")
    return sent


def _loop() -> None:
    from src.utils.indian_market_calendar import is_nse_holiday
    done: Dict[str, str] = {}
    while True:
        try:
            now = datetime.datetime.now(IST)
            day, hhmm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
            if ENGINE and now.weekday() < 5 and not is_nse_holiday(now.date())[0]:
                if "08:45" <= hhmm < "09:10" and done.get("load") != day:
                    done["load"] = day
                    ENGINE.load_daily()
                for slot in SCAN_TIMES:
                    end = (datetime.datetime.strptime(slot, "%H:%M") + datetime.timedelta(minutes=12)).strftime("%H:%M")
                    key = "scan " + slot
                    if slot <= hhmm < end and done.get(key) != day:
                        done[key] = day
                        ENGINE.refresh(wait=True)
                        if slot == "15:15" and ENGINE.state.get("status") == "done":
                            send_best(ENGINE.state)
        except Exception:
            logger.exception("Swing loop error")
        time.sleep(30)


def start(scheduler) -> None:
    build(scheduler)
    threading.Thread(target=_loop, daemon=True, name="swing-loop").start()
    logger.info("Swing engine started (hourly scans 10:15-15:15, pick at 15:15)")


def start_backtest() -> bool:
    if not ENGINE or BT.get("status") == "running":
        return False
    threading.Thread(target=backtest, args=(ENGINE,), daemon=True, name="swing-backtest").start()
    return True
