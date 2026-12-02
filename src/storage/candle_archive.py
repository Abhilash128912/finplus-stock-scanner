"""
FinPlus+ Scanner - permanent candle archive and filter log, kept in the Journal's cloud database.

Why: Render's free disk is wiped on every restart, so the local candle file starts empty. The archive
keeps 60 days of real broker 15m candles (enough for ATR 500 like TradingView) and every breakout the
scanner evaluated (taken or rejected, with the order-flow read) so filters can be judged later.

    push_candles  after each broker download: closed bars only           (cloud scanner only)
    restore       at startup: last 40 days into the local candle file    (cloud and laptop)
    log_scans     breakout decisions, one per symbol/state per 15m bar  (cloud scanner only)

Uses JOURNAL_URL and ADMIN_TOKEN. Never blocks a scan: pushes run in background threads, and any
failure is logged and skipped.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Iterable, List

import requests

from src.utils.time_and_logger import setup_logger

logger = setup_logger("CandleArchive")

DEFAULT_JOURNAL_URL = "https://finplus-trading-journal.onrender.com"
RESTORE_DAYS = 40
RESTORE_BATCH = 100
PUSH_BATCH = 150


def _cfg():
    url = os.getenv("JOURNAL_URL", DEFAULT_JOURNAL_URL).rstrip("/")
    key = os.getenv("ADMIN_TOKEN", "").strip()
    return url, key


def enabled() -> bool:
    return bool(_cfg()[1]) and os.getenv("CANDLE_ARCHIVE", "1") != "0"


def push_enabled() -> bool:
    # Only the cloud scanner writes (one writer); set CANDLE_ARCHIVE_PUSH=1 to force on a laptop
    return enabled() and (bool(os.getenv("RENDER")) or os.getenv("CANDLE_ARCHIVE_PUSH") == "1")


STATUS: Dict[str, Any] = {"last_post": {}, "posts_ok": 0, "posts_failed": 0, "restore": None}


def status() -> Dict[str, Any]:
    return dict(STATUS, enabled=enabled(), push_enabled=push_enabled(),
                render=bool(os.getenv("RENDER")), has_key=bool(_cfg()[1]))


def _post(path: str, items: List[Dict[str, Any]]) -> None:
    """Sends in batches. A failed batch is retried twice (after 5 s and 20 s) so candles are not lost
    when the Journal is busy or restarting."""
    url, key = _cfg()
    for i in range(0, len(items), PUSH_BATCH):
        batch = items[i:i + PUSH_BATCH]
        for attempt, wait in enumerate((0, 5, 20)):
            if wait:
                time.sleep(wait)
            try:
                r = requests.post(url + path, json={"items": batch},
                                  headers={"Authorization": f"Bearer {key}"}, timeout=60)
                STATUS["last_post"][path] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "http": r.status_code,
                                             "body": r.text[:160]}
                if r.status_code == 200:
                    STATUS["posts_ok"] += 1
                    break
                err = f"HTTP {r.status_code}"
            except requests.RequestException as e:
                err = type(e).__name__
            STATUS["last_error"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "path": path, "error": err,
                                    "attempt": attempt + 1}
            if attempt == 2:
                STATUS["posts_failed"] += 1
                logger.warning("Archive %s failed after 3 tries: %s", path, err)
                return


def push_candles(by_symbol: Dict[str, List[Dict[str, Any]]]) -> None:
    """by_symbol: {symbol: broker candles [{ts,o,h,l,c,v}]}. Drops the still-forming bar."""
    if not push_enabled() or not by_symbol:
        return
    now_ms = time.time() * 1000
    items = []
    for sym, candles in by_symbol.items():
        closed = []
        for c in candles or []:
            ts = float(c.get("ts") or 0)
            ts_ms = ts if ts > 1e11 else ts * 1000
            if ts_ms + 15 * 60 * 1000 <= now_ms and int(ts_ms) % (15 * 60 * 1000) == 0:
                closed.append(c)
        if closed:
            items.append({"symbol": sym, "candles": closed})
    if items:
        threading.Thread(target=_post, args=("/api/archive/candles", items), daemon=True).start()


def restore(symbols: Iterable[str], candle_store, days: int = RESTORE_DAYS) -> Dict[str, int]:
    """Loads archived candles into the local candle store. Returns {symbol: bars}."""
    if not enabled():
        return {}
    url, key = _cfg()
    syms = sorted({str(s).split(" ")[0].upper() for s in symbols if s})
    loaded: Dict[str, int] = {}
    for i in range(0, len(syms), RESTORE_BATCH):
        chunk = syms[i:i + RESTORE_BATCH]
        try:
            r = requests.get(f"{url}/api/archive/candles", params={"symbols": ",".join(chunk), "days": days},
                             headers={"Authorization": f"Bearer {key}"}, timeout=90)
        except requests.RequestException as e:
            logger.warning("Archive restore failed: %s", type(e).__name__)
            break
        if r.status_code != 200:
            logger.warning("Archive restore HTTP %s", r.status_code)
            break
        for sym, candles in ((r.json() or {}).get("candles") or {}).items():
            if candles:
                loaded[sym] = candle_store.save_broker_candles(sym, "15m", candles)
    STATUS["restore"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "symbols": len(loaded), "bars": sum(loaded.values())}
    if loaded:
        logger.info("Archive restore: %d symbols, %d bars", len(loaded), sum(loaded.values()))
    return loaded


BREAKOUT_STATES = {
    "BULLISH_IGNITION", "BEARISH_IGNITION", "LATE_SKIPPED", "BLOWOFF_WAIT", "AWAITING_BASE_FORMATION",
    "REJECTED_EMA50", "REJECTED_VWAP", "AWAITING_VOLUME", "REJECTED_WIDE_STOP", "REJECTED_ORDER_FLOW",
}


class ScanLogger:
    """Collects breakout decisions during a scan; one row per symbol + state per 15-minute bar."""

    def __init__(self) -> None:
        self._seen: Dict[str, str] = {}
        self._batch: List[Dict[str, Any]] = []

    def add(self, res: Dict[str, Any], category: str, bucket: str) -> None:
        state = res.get("ignition_state")
        if state not in BREAKOUT_STATES:
            return
        sym = str(res.get("symbol") or "").upper()
        key = f"{sym}|{state}"
        if self._seen.get(key) == bucket:
            return
        if len(self._seen) > 20000:
            self._seen.clear()
        self._seen[key] = bucket
        box = res.get("range_box") or {}
        flow = res.get("order_flow") or {}
        self._batch.append({
            "symbol": sym, "category": category, "state": state,
            "direction": res.get("signal_direction") or (1 if "BULL" in state else (-1 if "BEAR" in state else 0)),
            "score": res.get("confluence_score"), "price": res.get("last_price"),
            "level": box.get("top") if (res.get("signal_direction") or 0) >= 0 else box.get("bottom"),
            "stop": res.get("stop_level"), "reason": res.get("reason"),
            "detail": {"box": box, "order_flow": {"ok": flow.get("ok"), "points": flow.get("points"),
                                                   "reasons": flow.get("reasons"), **(flow.get("details") or {})},
                       "vol_pace": res.get("vol_pace")},
        })

    def flush(self) -> None:
        if not self._batch:
            return
        items, self._batch = self._batch, []
        if push_enabled():
            threading.Thread(target=_post, args=("/api/archive/scans", items), daemon=True).start()


_crypto_bucket: Dict[str, str] = {}


def archive_chart_only(symbol: str, fetch) -> None:
    """Chart-only coins (not traded, e.g. BTCUSD, XAUTUSD): save closed 15m candles once per bar."""
    if not push_enabled():
        return
    if _crypto_bucket.get(f"DELTA:{symbol}") == str(int(time.time() // 900)):
        return
    candles = fetch() or []
    if candles:
        archive_crypto(symbol, candles, {})


def archive_crypto(symbol: str, candles_15m: List[Dict[str, Any]], analysis: Dict[str, Any]) -> None:
    """Delta: closed 15m candles once per bar + breakout decisions, stored as 'DELTA:<symbol>'."""
    if not push_enabled():
        return
    bucket = str(int(time.time() // 900))
    name = f"DELTA:{symbol}"
    if _crypto_bucket.get(name) != bucket and candles_15m:
        _crypto_bucket[name] = bucket
        bars = [{"ts": int(c.get("time", 0)) * 1000, "o": c.get("open"), "h": c.get("high"), "l": c.get("low"),
                 "c": c.get("close"), "v": c.get("volume") or 0} for c in candles_15m[-120:]]
        push_candles({name: bars})
    d = str(analysis.get("directive") or "")
    if d in ("LONG_BREAKOUT", "SHORT_BREAKDOWN", "WATCH_BREAKOUT", "WATCH_BREAKDOWN"):
        key = f"{name}|{d}"
        if _crypto_bucket.get(key) == bucket:
            return
        _crypto_bucket[key] = bucket
        reason = str(analysis.get("reason") or "")
        state = {"LONG_BREAKOUT": "BULLISH_IGNITION", "SHORT_BREAKDOWN": "BEARISH_IGNITION"}.get(
            d, "REJECTED_ORDER_FLOW" if "order flow" in reason else "AWAITING_VOLUME")
        flow = analysis.get("order_flow") or {}
        item = {"symbol": name, "category": "CRYPTO", "state": state,
                "direction": 1 if "BREAKOUT" in d else -1, "score": analysis.get("confluence_score"),
                "price": analysis.get("ltp"), "level": analysis.get("box_top") if "BREAKOUT" in d else analysis.get("box_bottom"),
                "stop": analysis.get("stop_loss"), "reason": reason,
                "detail": {"box": analysis.get("range_box"), "vol_ratio": analysis.get("vol_ratio"),
                           "order_flow": {"ok": flow.get("ok"), "reasons": flow.get("reasons"), **(flow.get("details") or {})}}}
        threading.Thread(target=_post, args=("/api/archive/scans", [item]), daemon=True).start()
