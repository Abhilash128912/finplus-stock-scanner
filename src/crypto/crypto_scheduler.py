"""
FinPlus+ Crypto Delta - 24/7 Background Radar Scheduler
Continuously polls Delta India market data, runs multi-timeframe analytics, and manages paper positions.
"""

import os
import time
import asyncio
from typing import Dict, Any, List, Optional
from src.utils.time_and_logger import setup_logger, get_ist_iso, get_utc_iso
from src.crypto.delta_india_feed import DeltaIndiaFeed
from src.crypto.multi_timeframe_coiling import MultiTimeframeCoilingEngine
from src.crypto.crypto_paper_engine import CryptoPaperEngine
from src.notifications.journal_sender import send_pick
from src.crypto.crypto_config import load_contracts, CONFLUENCE_TRIGGER_THRESHOLD

logger = setup_logger("CryptoScheduler")

DIRECTIONS = {"BUY_LONG": "LONG", "SELL_SHORT": "SHORT"}


class HoldConfirm:
    """A live breakout counts only if it is still there on a later scan 40 s - 4 min after first seen."""

    def __init__(self, min_gap: float = 40.0, max_gap: float = 240.0):
        self.min_gap, self.max_gap = min_gap, max_gap
        self.first_seen: Dict[str, float] = {}

    def confirm(self, symbol: str, direction: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        key = f"{symbol}|{direction}"
        for k in [k for k in self.first_seen if k.startswith(symbol + "|") and k != key]:
            del self.first_seen[k]
        seen = self.first_seen.get(key)
        if seen is None or now - seen > self.max_gap:
            self.first_seen[key] = now
            return False
        return now - seen >= self.min_gap

    def reset(self, symbol: str) -> None:
        for k in [k for k in self.first_seen if k.startswith(symbol + "|")]:
            del self.first_seen[k]


US_SESSION_CATEGORIES = ("US_EQUITY", "INDEX_ETF")


def us_market_open(now_utc: Optional[float] = None) -> bool:
    """NYSE regular hours 09:30-16:00 New York time, Mon-Fri (US holidays not covered)."""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    ny = _dt.datetime.fromtimestamp(now_utc or time.time(), tz=ZoneInfo("America/New_York"))
    if ny.weekday() >= 5:
        return False
    return _dt.time(9, 30) <= ny.time() < _dt.time(16, 0)


def build_journal_pick(analysis: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Journal payload for a confirmed Delta breakout/breakdown (engine sets action only then)."""
    # Tokenised US stocks/ETFs trade 24x7 on Delta but only move with real liquidity in US hours
    if analysis.get("category") in US_SESSION_CATEGORIES and not us_market_open():
        return None
    direction = DIRECTIONS.get(analysis.get("action") or "")
    entry = float(analysis.get("entry_price") or 0)
    stop = float(analysis.get("stop_loss") or 0)
    if not direction or entry <= 0 or stop <= 0:
        return None
    if float(analysis.get("confluence_score") or 0) < CONFLUENCE_TRIGGER_THRESHOLD:
        return None
    return {
        "source": "delta",
        "market": "CRYPTO",
        "symbol": analysis["symbol"],
        "direction": direction,
        "entry": entry,
        "stop_loss": stop,
        "target": float(analysis.get("target_1") or 0) or None,
        "instrument": analysis.get("display_name") or analysis["symbol"],
        "score": float(analysis.get("confluence_score") or 0),
        "grade": analysis.get("grade"),
        "reason": str(analysis.get("reason") or "")[:300],
    }


class CryptoScheduler:
    def __init__(self):
        self.feed = DeltaIndiaFeed()
        self.engine = MultiTimeframeCoilingEngine()
        self.paper = CryptoPaperEngine()
        self.contracts = load_contracts()
        self.hold = HoldConfirm()

        self.is_running = False
        self._loop_task: Optional[asyncio.Task] = None
        self.latest_scan_results: List[Dict[str, Any]] = []
        self.priority_trade: Optional[Dict[str, Any]] = None
        self.last_scan_ts: float = 0.0
        self.notified_triggers: Dict[str, float] = {} # Symbol -> timestamp to prevent spam

    async def start(self):
        """Starts the persistent 24/7 async scan loop."""
        if self.is_running:
            return
        self.is_running = True
        logger.info(f"Starting 24/7 Crypto Delta Radar Scheduler across {len(self.contracts)} instruments...")
        self._loop_task = asyncio.create_task(self._scan_loop())

    async def stop(self):
        """Halts the scan loop gracefully."""
        self.is_running = False
        if self._loop_task:
            self._loop_task.cancel()
        logger.info("Crypto Delta Radar Scheduler stopped.")

    async def run_single_scan(self) -> List[Dict[str, Any]]:
        """Executes a single scan cycle synchronously in threadpool."""
        return await asyncio.to_thread(self._execute_scan)

    def _execute_scan(self) -> List[Dict[str, Any]]:
        """Worker method for single scan execution."""
        tickers = self.feed.get_all_tickers()
        results = []
        live_prices = {}
        top_trade = None
        max_score = -1

        # Chart-only coins: keep a saved copy of their 15m candles (never traded)
        traded = {c["symbol"] for c in self.contracts}
        for chart_sym in ("BTCUSD", "XAUTUSD"):
            if chart_sym in traded:
                continue
            try:
                from src.storage.candle_archive import archive_chart_only
                archive_chart_only(chart_sym, lambda s=chart_sym: self.feed.get_candles(s, resolution="15m", count=600))
            except Exception as arch_err:
                logger.debug(f"Chart archive skipped for {chart_sym}: {arch_err}")

        for c in self.contracts:
            sym = c["symbol"]
            ticker = tickers.get(sym, {})
            ltp = float(ticker.get("close", 0.0))
            if ltp <= 0:
                ltp = float(ticker.get("mark_price", 0.0))
            if ltp > 0:
                live_prices[sym] = ltp

            # 15m: 600 bars so the LuxAlgo Range Detector runs with ATR 500 exactly as on TradingView
            candles_15m = self.feed.get_candles(sym, resolution="15m", count=600)
            candles_5m = self.feed.get_candles(sym, resolution="5m", count=100)

            analysis = self.engine.analyze_symbol(
                symbol=sym,
                candles_15m=candles_15m,
                candles_5m=candles_5m,
                ltp_override=ltp
            )
            try:  # permanent copy in the Journal archive (candles + breakout decisions)
                from src.storage.candle_archive import archive_crypto
                archive_crypto(sym, candles_15m, analysis)
            except Exception as arch_err:
                logger.debug(f"Crypto archive skipped for {sym}: {arch_err}")

            # Enrich with contract specifications
            analysis["display_name"] = c.get("display_name", sym)
            analysis["category"] = c.get("category", "CRYPTO")
            analysis["contract_value"] = c.get("contract_value", 1.0)
            analysis["tick_size"] = c.get("tick_size", 0.01)
            analysis["default_lot"] = c.get("default_lot", 1)
            analysis["change_24h"] = float(ticker.get("ltp_change_24h", 0.0)) if ticker else 0.0
            analysis["high_24h"] = float(ticker.get("high", 0.0)) if ticker else 0.0
            analysis["low_24h"] = float(ticker.get("low", 0.0)) if ticker else 0.0
            analysis["volume_24h"] = float(ticker.get("volume", 0.0)) if ticker else 0.0
            analysis["funding_rate"] = float(ticker.get("funding_rate", 0.0)) if ticker else 0.0

            # Tokenised US stocks/ETFs: outside NYSE hours the price barely moves, so any "squeeze" is fake
            if analysis["category"] in US_SESSION_CATEGORIES and not us_market_open():
                analysis["directive"] = "US_MARKET_CLOSED"
                analysis["action"] = None
                analysis["confluence_score"] = 0
                analysis["reason"] = "US market closed - this tokenised stock hardly trades now. Calls only in US hours (20:00-02:30 IST)."

            # TEST: trend-continuation pullback (scorecard only, never the phone)
            try:
                from src.crypto import trend_pullback
                tp = None
                if not (analysis["category"] in US_SESSION_CATEGORIES and not us_market_open()):
                    tp = trend_pullback.latest(candles_15m, time.time())
                analysis["trend_test"] = ({"direction": "LONG" if tp["dir"] > 0 else "SHORT",
                                           "entry": tp["entry"], "stop": round(tp["stop"], 6)} if tp else None)
                if tp:
                    send_pick(trend_pullback.journal_pick(sym, tp, analysis["display_name"]),
                              bar_key="trend " + str(int(tp["time"])))
            except Exception as tp_err:
                logger.debug(f"Trend test skipped for {sym}: {tp_err}")

            # TEST: momentum breakout (6h high/low on 2x volume) - scorecard only
            try:
                from src.crypto import momentum_breakout
                mb = None
                # Off by default: the 45-day backtest lost heavily (981 trades, 21% right at 2R). MOMENTUM_TEST=1 to run.
                if os.getenv("MOMENTUM_TEST", "0") == "1" and not (analysis["category"] in US_SESSION_CATEGORIES and not us_market_open()):
                    mb = momentum_breakout.latest(candles_15m, time.time())
                analysis["momentum_test"] = ({"direction": "LONG" if mb["dir"] > 0 else "SHORT", "entry": mb["entry"],
                                              "stop": round(mb["stop"], 6)} if mb else None)
                if mb:
                    send_pick(momentum_breakout.journal_pick(sym, mb, analysis["display_name"]),
                              bar_key="momentum " + str(int(mb["time"])))
            except Exception as mb_err:
                logger.debug(f"Momentum test skipped for {sym}: {mb_err}")

            results.append(analysis)

            score = analysis.get("confluence_score", 0)
            vol_ratio = float(analysis.get("vol_ratio") or 0.0)  # None = unknown volume
            entry = analysis.get("entry_price")
            sl = analysis.get("stop_loss")
            sl_pct = (abs(entry - sl) / entry * 100.0) if entry and sl and entry > 0 else 0.0
            is_wide_sl = sl_pct > 3.0
            mtf_aligned = bool(analysis.get("five_min_aligned", False))

            # Dynamic Grade computation for Crypto:
            # Grade A: Exceptional confluence (>=85), volume surge (>=1.2x), 5m MTF alignment, tight SL
            # Grade C: Sub-optimal score (<70), wide SL (>3.0%), or weak breakout volume (<0.9x)
            # Grade B: Standard valid coiling squeeze (70-84 pts)
            if score >= 85 and vol_ratio >= 1.2 and mtf_aligned and not is_wide_sl:
                dyn_grade = "A"
            elif score < 70 or is_wide_sl or vol_ratio < 0.9:
                dyn_grade = "C"
            else:
                dyn_grade = "B"
            analysis["grade"] = dyn_grade

            if score > max_score:
                max_score = score
                top_trade = analysis

            # Confirmed breakouts go to the Journal, which paper-trades them and decides
            # which ones reach the phone. This app no longer opens its own paper trades or sends ntfy.
            pick = build_journal_pick(analysis)
            if not pick:
                self.hold.reset(sym)
            elif not self.hold.confirm(sym, pick["direction"]):
                pick = None  # first sighting: must still hold on the next scan (~45 s later)
            if pick:
                send_pick(pick, bar_key=str(int(time.time() // 900)))

        # Sort results by confluence score descending
        results.sort(key=lambda r: r.get("confluence_score", 0), reverse=True)
        self.latest_scan_results = results
        self.priority_trade = top_trade
        self.last_scan_ts = time.time()

        return results

    def refresh_open_positions_live(self) -> Dict[str, Any]:
        """
        Fast real-time price refresher (<50ms).
        Queries live quotes for all currently open positions, trails SLs, and updates PnL in INR.
        """
        if not self.paper.active_positions:
            return self.paper.get_status_dict()

        tickers = self.feed.get_all_tickers()
        live_prices = {}
        for pos in self.paper.active_positions.values():
            sym = pos["symbol"]
            ticker = tickers.get(sym)
            if ticker:
                p = float(ticker.get("close", 0.0)) or float(ticker.get("mark_price", 0.0))
                if p > 0:
                    live_prices[sym] = p

        if live_prices:
            closed_trades, trailed_trades = self.paper.update_positions(live_prices)

        # Enforce hard 30-position ceiling across both crypto and equities
        max_allowed = int(os.getenv("MAX_ACTIVE_POSITIONS", "30"))
        main_open = 0
        if hasattr(self.paper, "main_paper_tracker") and self.paper.main_paper_tracker:
            main_open = sum(1 for p in self.paper.main_paper_tracker.active_positions.values() if p.get("status") == "OPEN")
        tot = len(self.paper.active_positions) + main_open
        if tot > max_allowed and len(self.paper.active_positions) > 0:
            excess = tot - max_allowed
            open_sorted = sorted(self.paper.active_positions.values(), key=lambda x: x.get("entry_time_ist", ""))
            for p in open_sorted[:excess]:
                curr_p = live_prices.get(p["symbol"], p.get("current_price", p["entry_price"]))
                closed = self.paper.close_position(p["position_id"], curr_p, "MAX_CONCURRENT_LIMIT_SQUAREOFF")

        return self.paper.get_status_dict()

    async def _scan_loop(self):
        """Internal asynchronous loop running every 45-60 seconds."""
        while self.is_running:
            try:
                await self.run_single_scan()
            except Exception as e:
                logger.error(f"Error during crypto scan loop: {e}")
            await asyncio.sleep(45)
