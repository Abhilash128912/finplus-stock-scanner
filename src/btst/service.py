"""Wires the BTST engine into the scanner: daily research at 10:15 (preview) and 10:30 (paper picks to the Journal).
A choppy market holds the calls (re-checked every 5 minutes until 3:10 PM) instead of cancelling them for the day.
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

    def stock_futures(sym: str) -> List[Dict[str, str]]:
        from src.feeds.option_quote_provider import IndstocksQuoteProvider     # filled when instruments() is read
        return IndstocksQuoteProvider._stock_futures.get(sym, [])

    ENGINE = BTSTEngine(headers, lambda s: feed.resolve_scrip_code(s) if feed else None, candles, instruments)
    ENGINE.stock_futures = stock_futures

    def pre_run():
        try:
            from src.btst.engine import UNIVERSE
            scheduler.history.fetch(list(UNIVERSE), lookback_hours=30)  # fresh 15m bars for the first-hour move
        except Exception as exc:
            logger.info("BTST 15m refresh skipped: %s", exc)
    ENGINE.pre_run = pre_run
    return ENGINE


def no_pick_note(state: Dict[str, Any]) -> str:
    best = max((r.get("confidence", 0) for r in state.get("stocks") or []), default=0)
    missing = (state.get("data") or {}).get("missing") or []
    need = f"best score {best:g}, needs {MIN_CONFIDENCE:g}."
    if missing:
        return f"No picks, and data was missing: {', '.join(missing)}. {need[0].upper()}{need[1:]} Do not read this as a quiet market."
    return f"No picks: all data arrived, {need}"


def send_picks(state: Dict[str, Any]) -> List[str]:
    from src.notifications.journal_sender import send_pick
    sent = []
    day = datetime.datetime.now(IST).strftime("%Y-%m-%d")
    for r in state.get("stocks") or []:
        if len(sent) >= MAX_PICKS or r.get("confidence", 0) < MIN_CONFIDENCE:
            break
        pick = journal_pick(r)
        if pick and send_pick(pick, bar_key="btst " + day):
            sent.append(pick["instrument"])
    LAST_SENT.update({"day": day, "picks": sent, "note": "" if sent else no_pick_note(state)})
    logger.info("BTST picks sent: %s", sent or "none (nothing reached the bar)")
    return sent


WAIT_UNTIL = os.getenv("BTST_WAIT_UNTIL", "15:10")   # last time a held (choppy) BTST call can still be validated
TREND_RETRY_SECONDS, TREND_WAIT_SECONDS = 60, 900      # trend missing: ask every minute, for 15 minutes at most
RECHECK_SECONDS = 300                                   # while held, re-read the market trend every 5 minutes


def regime_now() -> Optional[str]:
    """The Market Breadth app's trend code right now (UPTREND, CHOPPY, ...), or None when it can't be read."""
    import requests
    from src.btst.engine import BREADTH_URL
    try:
        reg = (requests.get(BREADTH_URL + "/api/breadth", timeout=20).json() or {}).get("market_regime") or {}
        return (reg.get("trend") or {}).get("code") or reg.get("regime")
    except Exception as exc:
        logger.info("BTST trend re-check failed: %s", type(exc).__name__)
        return None


def is_choppy(regime: Optional[str]) -> bool:
    from src.btst.engine import BLOCK_CHOPPY, choppy_reason
    return bool(BLOCK_CHOPPY and choppy_reason({"regime": regime}))


def step(now: datetime.datetime, mem: Dict[str, Any]) -> None:
    """One tick of the daily BTST routine.
    10:15 preview. From 10:30: research and send the picks. A choppy market only HOLDS the calls: the trend is
    re-read every 5 minutes, and the first time it shows any trend (up, strong up, down, strong down) the research
    is run again with fresh prices and the picks are sent. Nothing is sent after WAIT_UNTIL (default 3:10 PM).
    A MISSING trend (the breadth app does not answer) is asked again every minute; after 15 minutes the research runs
    once more and its picks go out without the trend, flagged."""
    day, hhmm, ts = now.strftime("%Y-%m-%d"), now.strftime("%H:%M"), now.timestamp()
    if "10:15" <= hhmm < "10:28" and mem.get("preview") != day:
        mem["preview"] = day
        ENGINE.refresh()
    if not ("10:30" <= hhmm < WAIT_UNTIL) or mem.get("picks") == day:
        return
    if mem.get("tried") == day:                       # held: wait for a trend
        since = mem.get("trend_missing_since")
        if ts - mem.get("checked", 0) < (TREND_RETRY_SECONDS if since else RECHECK_SECONDS):
            return
        mem["checked"] = ts
        reg = regime_now()
        if since and reg and is_choppy(reg):        # the trend is back, and it is choppy: hold as usual
            mem["trend_missing_since"] = None
            LAST_SENT["status"] = f"held: market {reg} at {hhmm}, waiting for a trend until {WAIT_UNTIL}"
        gave_up = bool(since) and not reg and ts - since >= TREND_WAIT_SECONDS
        if (not reg and not gave_up) or is_choppy(reg):
            return
        logger.info("BTST: market now %s at %s - re-running the held calls", reg, hhmm)
    mem["tried"], mem["checked"] = day, ts
    ENGINE.refresh(wait=True)
    st = ENGINE.state
    if st.get("status") != "done":
        LAST_SENT.update({"day": day, "picks": [], "note": "", "status": f"research failed at {hhmm}, retrying"})
        return
    reg = (st.get("context") or {}).get("regime")
    since = mem.get("trend_missing_since")
    if not reg and (since is None or ts - since < TREND_WAIT_SECONDS):
        mem["trend_missing_since"] = since or ts
        LAST_SENT.update({"day": day, "picks": [], "note": "", "status": f"market trend missing at {hhmm}, asking again every minute"})
        return
    mem["trend_missing_since"] = None
    if is_choppy(reg):
        LAST_SENT.update({"day": day, "picks": [], "note": "", "status": f"held: market {reg} at {hhmm}, waiting for a trend until {WAIT_UNTIL}"})
        logger.info("BTST: market %s at %s - calls held until a trend forms", reg, hhmm)
        return
    mem["picks"] = day
    send_picks(st)
    LAST_SENT["status"] = f"validated at {hhmm} (market {reg or 'trend missing'})"


SAVE_FROM, SAVE_UNTIL, SAVE_RETRY_SECONDS = "15:35", "17:00", 600   # NSE's closing OI is settled a few minutes after 3:30


def save_daily_oi(now: datetime.datetime) -> int:
    from src.btst import oi_history
    n = oi_history.save(ENGINE.daily_oi(now.date()))
    logger.info("BTST daily OI saved: %d stocks", n)
    return n


def save_step(now: datetime.datetime, mem: Dict[str, Any]) -> None:
    """Saves the day's closing OI once, retrying every 10 minutes until 5 PM."""
    day, ts = now.strftime("%Y-%m-%d"), now.timestamp()
    if not (SAVE_FROM <= now.strftime("%H:%M") < SAVE_UNTIL) or mem.get("oi_saved") == day:
        return
    if ts - mem.get("oi_tried", 0) < SAVE_RETRY_SECONDS:
        return
    mem["oi_tried"] = ts
    if save_daily_oi(now):
        mem["oi_saved"] = day


def _loop() -> None:
    from src.utils.indian_market_calendar import is_nse_holiday
    mem: Dict[str, Any] = {}
    while True:
        try:
            now = datetime.datetime.now(IST)
            if ENGINE and now.weekday() < 5 and not is_nse_holiday(now.date())[0]:
                step(now, mem)
                save_step(now, mem)
        except Exception:
            logger.exception("BTST loop error")
        time.sleep(30)


def start(scheduler) -> None:
    build(scheduler)
    threading.Thread(target=_loop, daemon=True, name="btst-loop").start()
    logger.info("BTST options engine started (preview 10:15, picks from 10:30; choppy market holds calls until %s)", WAIT_UNTIL)
