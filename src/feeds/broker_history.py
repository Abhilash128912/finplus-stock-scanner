"""
FinPlus+ Scanner - real 15m candles from the INDstocks historical API.

Why: bars built from quote snapshots are approximate. Closed bars are replaced with the broker's own
OHLCV, so ranges, ATR and volume are real. Also rebuilds history after a Render restart (empty disk).

GET /market/historical/15minute?scrip-codes=A,B,C,D,E&start_time=<ms>&end_time=<ms>
    up to 5 scrip codes per call, 7 days max for 15minute. Response: data[scrip].candles[{ts,o,h,l,c,v}].
Index codes (NIDX_/BIDX_) may not be served; those keep the live-built bars.
"""

from __future__ import annotations

import time
from typing import Callable, Dict, Iterable, List, Optional

import requests

from src.storage import candle_archive

from src.utils.time_and_logger import setup_logger

logger = setup_logger("BrokerHistory")

BASE_URL = "https://api.indstocks.com"
ENDPOINT = "/market/historical/15minute"
BATCH = 5
PACE_SECONDS = 0.35


class BrokerHistory:
    def __init__(self, auth_client, resolve_scrip: Callable[[str], Optional[str]], candle_store):
        self.auth_client = auth_client
        self.resolve_scrip = resolve_scrip
        self.candle_store = candle_store
        self.last_run: Dict[str, float] = {}

    def _headers(self, force: bool = False) -> Optional[Dict[str, str]]:
        if not self.auth_client:
            return None
        try:
            if force:
                self.auth_client.force_refresh_token()
            return self.auth_client.get_auth_headers()
        except Exception as e:
            logger.warning("No broker token for history: %s", type(e).__name__)
            return None

    def fetch(self, symbols: Iterable[str], lookback_hours: float, end_offset_hours: float = 0.0) -> Dict[str, int]:
        """Fetches and stores 15m candles for the given symbols. Returns {symbol: bars_saved}.
        end_offset_hours moves the window back in time (for loading older weeks, 7 days per call)."""
        pairs = []
        for sym in symbols:
            code = self.resolve_scrip(sym)
            if code and code.startswith(("NSE_", "BSE_", "NFO_", "BFO_")):
                pairs.append((sym, code))
        end_ms = int((time.time() - end_offset_hours * 3600) * 1000)
        start_ms = end_ms - int(min(lookback_hours, 7 * 24) * 3600 * 1000)
        saved: Dict[str, int] = {}
        to_archive: Dict[str, list] = {}
        headers = self._headers()
        if headers is None:
            return saved
        for i in range(0, len(pairs), BATCH):
            chunk = pairs[i:i + BATCH]
            params = {"scrip-codes": ",".join(c for _, c in chunk), "start_time": start_ms, "end_time": end_ms}
            resp = None
            for attempt in (1, 2):
                try:
                    resp = requests.get(BASE_URL + ENDPOINT, headers=headers, params=params, timeout=10)
                except requests.RequestException as e:
                    logger.warning("History request failed: %s", type(e).__name__)
                    resp = None
                    break
                if resp.status_code in (401, 403) and attempt == 1:
                    headers = self._headers(force=True) or headers
                    continue
                if resp.status_code == 429 and attempt == 1:
                    time.sleep(5)
                    continue
                break
            if resp is None or resp.status_code != 200:
                if resp is not None:
                    logger.warning("History HTTP %s for %s", resp.status_code, params["scrip-codes"])
                time.sleep(PACE_SECONDS)
                continue
            try:
                data = resp.json().get("data") or {}
            except ValueError:
                data = {}
            for sym, code in chunk:
                candles = (data.get(code) or {}).get("candles") or []
                if candles:
                    saved[sym] = self.candle_store.save_broker_candles(sym, "15m", candles)
                    to_archive[sym] = candles
            time.sleep(PACE_SECONDS)
        logger.info("Broker history: %d/%d symbols saved (%dh lookback)", len(saved), len(pairs), lookback_hours)
        candle_archive.push_candles(to_archive)  # permanent copy in the cloud database (closed bars only)
        return saved

    def backfill_full(self, symbols: List[str]) -> Dict[str, int]:
        """7 days for every symbol (startup and once a day before the open)."""
        self.last_run["full"] = time.time()
        return self.fetch(symbols, lookback_hours=7 * 24)

    def backfill_deep(self, symbols: List[str], days: int = 35) -> Dict[str, int]:
        """Older weeks (7 days per call) so ATR(500) has the ~520 bars TradingView's Range Detector uses.
        Runs in the background once a day; stops early if the broker returns nothing for a week."""
        self.last_run["deep"] = time.time()
        total: Dict[str, int] = {}
        for week in range(1, max(1, days // 7)):
            got = self.fetch(symbols, lookback_hours=7 * 24, end_offset_hours=week * 7 * 24)
            if not got:
                logger.info("Broker history: nothing older than %d weeks, stopping deep load", week)
                break
            for k, v in got.items():
                total[k] = total.get(k, 0) + v
        return total

    def refresh_closed_bars(self, symbols: List[str]) -> Dict[str, int]:
        """Replaces the last ~2 hours of bars with the broker's (run after each 15m bar closes)."""
        self.last_run["refresh"] = time.time()
        return self.fetch(symbols, lookback_hours=2)
