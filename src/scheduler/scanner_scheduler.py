"""
FinPlus+ Scanner Scheduler & Continuous Evaluation Loop
Orchestrates data fetching, closed-candle LuxAlgo range calculation,
fail-closed App #1 confluence check, Shortlist Engine evaluation,
and strict 30-minute NTFY pulse dispatching.
"""

import os
import threading
import time
import asyncio
from typing import Dict, Any, List, Optional, Tuple, Set
from src.feeds.market_data_feed import MarketDataFeed
from src.analytics.range_detector_engine import RangeDetectorEngine
from src.analytics.regime_interceptor import App1RegimeInterceptor
from src.analytics.shortlist_engine import ShortlistEngine
from src.analytics.multi_setup_engine import MultiSetupEngine
from src.notifications.ntfy_dispatcher import NTFYDispatcher
from src.paper.live_paper_tracker import LivePaperTracker
from src.paper.indmoney_live_feed import INDMoneyLiveFeed
from src.storage.schedule_ledger import ScheduleLedger
from src.storage.candle_store import CandleStore
from src.storage.firestore_backend import FirestoreBackend
from src.feeds.broker_history import BrokerHistory
from src.feeds.index_futures import IndexFutures, CONFIRM_INDICES
from src.utils.time_and_logger import setup_logger, get_utc_iso, get_ist_time_str, is_market_open_ist, get_ist_now
from src.utils.indian_market_calendar import is_equity_market_open_ist, is_nse_holiday

logger = setup_logger("ScannerScheduler")

class ScannerScheduler:
    def __init__(self):
        self.feed = MarketDataFeed(
            cache_ttl_seconds=60,
            max_lot_size=500,
            top_n_fno_stocks=150,
            top_n_cash_stocks=750
        )
        # Live detector uses ATR 100 as temporary value per Step 1 requirement (ATR 500 cannot be supported without 522 bars in cache)
        self.detector = RangeDetectorEngine(length=20, mult=1.0, atr_len=500)
        logger.info("[ScannerScheduler] LIVE range detector: LuxAlgo defaults length 20, mult 1.0, ATR 500 (shorter ATR only while history loads).")

        self.live_hold_buffer: Dict[str, Tuple[float, float, int]] = {} # symbol -> (price, trigger_ts, direction)
        from src.storage.candle_archive import ScanLogger
        self.scan_log = ScanLogger()  # every breakout taken or rejected -> cloud filter log
        self.MAX_CHASE_PCT = 0.80 # Lateness threshold (log only)
        self.interceptor = App1RegimeInterceptor(timeout_secs=8.0)  # cached 60s; Render-to-Render can be slow
        self.shortlist_engine = ShortlistEngine()
        self.multi_setup_engine = MultiSetupEngine()
        self.dispatcher = NTFYDispatcher(min_interval_seconds=1800) # Strict 30 mins
        self.paper_tracker = LivePaperTracker()
        self.indmoney_feed = INDMoneyLiveFeed(cache_ttl_seconds=5.0)
        self.ledger = ScheduleLedger()
        self.candle_store = CandleStore()
        self.firestore = FirestoreBackend()
        self.history = BrokerHistory(getattr(self.indmoney_feed, "auth_client", None),
                                     self.indmoney_feed.resolve_scrip_code, self.candle_store)
        self.index_futures = IndexFutures(getattr(self.paper_tracker, "option_quote_provider", None),
                                          self.indmoney_feed, self.candle_store)
        self._history_full_date: Optional[str] = None
        self._history_refresh_bucket: Optional[str] = None
        if hasattr(self.paper_tracker, "set_firestore_backend"):
            self.paper_tracker.set_firestore_backend(self.firestore)
        else:
            self.paper_tracker.firestore = self.firestore
        
        self.latest_scan_results: List[Dict[str, Any]] = []
        self.latest_shortlist: Dict[str, Any] = {}
        self.last_scan_utc: str = get_utc_iso()
        self.is_running: bool = False
        self._dispatched_slots: set = set()
        self.is_stale_feed: bool = False
        self._last_proactive_refresh_date: Optional[str] = None
        self.consecutive_good_broker_cycles: int = 0
        self.fallback_active: bool = False
        self.last_fallback_batch_time: float = 0.0
        self.legacy_yahoo_scan_path_enabled: bool = False # Safety valve config flag

    def sync_broker_history(self, universe: List[Dict[str, Any]], now_ist) -> None:
        """Real broker candles: full 7-day load once a day (or after a restart), then after every
        15m bar close replace the last 2 hours with the broker's closed bars (background)."""
        history = getattr(self, "history", None)
        if history is None:
            return
        symbols = [str(it.get("symbol", "")).split(" ")[0].upper() for it in universe if it.get("symbol")]
        idx_fut = getattr(self, "index_futures", None)
        if idx_fut is not None:
            try:
                symbols = idx_fut.all_keys() + symbols   # index futures first
            except Exception as e:
                logger.warning(f"Index futures unavailable: {e}")
        today = now_ist.strftime("%Y-%m-%d")
        if getattr(self, "_history_full_date", None) != today:
            self._history_full_date = today
            # After a restart the local candle file is empty: reload up to 40 days from the permanent archive
            enough_history = False
            if not getattr(self, "_archive_restored", False):
                self._archive_restored = True
                try:
                    from src.storage import candle_archive
                    loaded = candle_archive.restore(symbols, history.candle_store)
                    enough_history = bool(loaded) and sorted(loaded.values())[len(loaded) // 2] >= 520
                except Exception as e:
                    logger.warning(f"Candle archive restore failed: {e}")
            try:
                history.backfill_full(symbols)
            except Exception as e:
                logger.warning(f"Broker history backfill failed: {e}")
            # Older weeks in the background: ATR(500) needs ~5 weeks of 15m bars (TradingView parity)
            if not enough_history:
                threading.Thread(target=history.backfill_deep, args=(symbols,), daemon=True).start()
            self._history_refresh_bucket = now_ist.strftime("%Y-%m-%d %H:") + f"{now_ist.minute // 15 * 15:02d}"
            return
        bucket = now_ist.strftime("%Y-%m-%d %H:") + f"{now_ist.minute // 15 * 15:02d}"
        if bucket != getattr(self, "_history_refresh_bucket", None) and now_ist.minute % 15 >= 1:
            self._history_refresh_bucket = bucket
            threading.Thread(target=history.refresh_closed_bars, args=(symbols,), daemon=True).start()

    def scan_universe_now(self) -> List[Dict[str, Any]]:
        """Scans all dynamic universe items synchronously (runs in worker pool)."""
        is_open, open_reason = is_equity_market_open_ist()
        now_ist = get_ist_now()
        if not is_open:
            # Pre-open (08:45-09:15 on weekdays): load 7 days of real broker candles once a day
            if now_ist.weekday() < 5 and (8, 45) <= (now_ist.hour, now_ist.minute) < (9, 15):
                self.sync_broker_history(self.feed.get_all_universe_items(), now_ist)
            logger.info(f"Market Closed Gate Active: {open_reason}. Scanning skipped.")
            return self.latest_scan_results

        universe = self.feed.get_all_universe_items()
        _scan_t0 = time.time()
        self.sync_broker_history(universe, now_ist)
        results = []
        
        logger.info(f"Starting universe scan ({len(universe)} dynamic instruments: F&O Options + Intraday Cash)...")
        
        # Batch prefetch candles in chunks of 35 (cuts scan down to ~25s and eliminates rate limits)
        # (No bulk candle prefetch: it loaded every stock here, then the 60 s cache had expired by the
        # time the loop reached most stocks, so each was loaded twice. Each stock is now loaded once, in the loop,
        # and quiet stocks are not loaded at all.)

        # Batch prefetch ALL live quotes from INDmoney broker API upfront in one fast sweep
        all_symbols = [item.get("symbol") for item in universe if item.get("symbol")]
        try:
            all_symbols += self.index_futures.all_keys()
        except Exception as e:
            logger.warning(f"Index futures quotes skipped: {e}")
        ind_quotes_map = {}
        if self.indmoney_feed:
            try:
                ind_quotes_map = self.indmoney_feed.fetch_batch_quotes(all_symbols)
            except Exception as e:
                logger.warning(f"INDmoney batch prefetch error: {e}")

        # Once a day at the open: confirm each index spot code against its future
        try:
            if getattr(self, "_index_code_check_date", None) != get_ist_now().strftime("%Y-%m-%d"):
                extra = self.indmoney_feed.fetch_batch_quotes(["BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"])
                self.index_futures.check_codes({**ind_quotes_map, **(extra or {})})
                self._index_code_check_date = get_ist_now().strftime("%Y-%m-%d")
        except Exception as chk_err:
            logger.debug(f"Index code check skipped: {chk_err}")

        # Phase 2C: Build 15m and 5m bars from INDmoney quotes with extreme wick correction
        for q_sym, q_data in ind_quotes_map.items():
            try:
                ltp = float(q_data.get("ltp", 0.0))
                if ltp > 0:
                    dh = float(q_data.get("day_high", ltp))
                    dl = float(q_data.get("day_low", ltp))
                    dv = int(q_data.get("volume") or 0) or None
                    self.candle_store.update_live_candle_bar(q_sym, "15m", ltp, day_high=dh, day_low=dl, day_volume=dv)
                    self.candle_store.update_live_candle_bar(q_sym, "5m", ltp, day_high=dh, day_low=dl, day_volume=dv)
            except Exception:
                pass

        # Track broker health and consecutive good cycles
        if is_open and self.indmoney_feed:
            last_fetch = getattr(self.indmoney_feed, "_last_fetch_time", 0.0)
            if last_fetch <= 0.0:
                feed_age = 999.0
                feed_age_desc = "no tick yet"
            else:
                feed_age = time.time() - last_fetch
                feed_age_desc = f"{int(feed_age)}s"

            if feed_age <= 60.0 and len(ind_quotes_map) > 0:
                self.consecutive_good_broker_cycles += 1
                if self.is_stale_feed:
                    self.is_stale_feed = False
                    if hasattr(self, "paper_tracker") and self.paper_tracker:
                        self.paper_tracker.is_stale_feed = False
                    logger.info("INDmoney feed restored: broker quotes fresh and responsive.")
                # Fallback ends after 2 consecutive good broker cycles
                if self.fallback_active and self.consecutive_good_broker_cycles >= 2:
                    self.fallback_active = False
                    logger.info("FALLBACK_GUARD DEACTIVATED: broker healthy for 2 consecutive cycles.")
                    self.dispatcher.send_fallback_guard_alert("END", "Broker recovered with fresh quotes.")
            else:
                self.consecutive_good_broker_cycles = 0
                if feed_age > 60.0:
                    self.is_stale_feed = True
                    if hasattr(self, "paper_tracker") and self.paper_tracker:
                        self.paper_tracker.is_stale_feed = True
                    logger.warning(f"Feed data is {feed_age_desc} old (>60s). Feed marked STALE_FEED.")
        elif not is_open:
            # During market off-hours or evening session, ensure stale feed flag is clear
            # so off-hours scans, MCX commodities, and crypto are never paralyzed
            if self.is_stale_feed:
                self.is_stale_feed = False
                if hasattr(self, "paper_tracker") and self.paper_tracker:
                    self.paper_tracker.is_stale_feed = False

        # Determine active open symbols and top-3 priority symbols for fallback guard
        open_symbols = set()
        if hasattr(self, "paper_tracker") and self.paper_tracker:
            open_symbols = {p["symbol"].split()[0].upper() for p in self.paper_tracker.active_positions.values()}

        top3_symbols = set()
        if hasattr(self, "latest_shortlist") and self.latest_shortlist:
            for k in ["best_intraday_stock", "best_stock_option", "sensex_radar", "nifty_radar"]:
                it = self.latest_shortlist.get(k)
                if it and it.get("symbol"):
                    top3_symbols.add(it["symbol"].split()[0].upper())

        priority_symbols = open_symbols | top3_symbols
        last_fetch = getattr(self.indmoney_feed, "_last_fetch_time", 0.0) if self.indmoney_feed else 0.0
        if last_fetch <= 0.0:
            feed_age_sec = 999.0
            feed_age_desc = "no tick yet"
        else:
            feed_age_sec = time.time() - last_fetch
            feed_age_desc = f"{int(feed_age_sec)}s"

        # Check if fallback guard is triggering for the first time
        if feed_age_sec > 180.0 and len(priority_symbols) > 0 and not self.fallback_active:
            self.fallback_active = True
            logger.warning(f"FALLBACK_GUARD ACTIVATED: broker stale {feed_age_desc} (>180s) on priority symbols {priority_symbols}")
            self.dispatcher.send_fallback_guard_alert("START", f"Broker stale {feed_age_desc}. Prioritizing {len(priority_symbols)} symbols.")

        # Daily Funnel Metrics & Trigger Candidate Collection (Phase 6c, 6d)
        funnel_counts = {
            "total_symbols_scanned": len(universe),
            "candidates_detected": 0,
            "removed_insufficient_history": 0,
            "removed_stale_feed": 0,
            "removed_data_suspect": 0,
            "removed_regime_veto": 0,
            "removed_late": 0,
            "removed_wide_sl": 0,
            "suggestions_opened_on_panel": 0,
            "ntfy_triggers_sent": 0
        }
        candidate_triggers: List[Dict[str, Any]] = []

        # Check App #1 regime and data status (Requirement 4: SKIPPED_NO_REGIME)
        success_reg, reg_data = self.interceptor.fetch_current_regime()
        is_regime_outage, regime_outage_reason = self.interceptor.check_regime_outage(reg_data, success_reg)

        if is_regime_outage:
            logger.warning(
                "SKIPPED_NO_REGIME: App #1 regime is UNKNOWN or feed STALE/PARTIAL (%s). Skipping all new signals.",
                regime_outage_reason
            )
            # Send one ntfy alert per outage (not per cycle)
            if not getattr(self, "_regime_outage_alerted", False):
                self._regime_outage_alerted = True
                trend_code = (reg_data.get("regime") or reg_data.get("trend", {}).get("code", "UNKNOWN")).upper()
                data_status = (reg_data.get("data_status") or "UNKNOWN").upper()
                self.dispatcher.send_regime_outage_alert(trend_code, data_status, regime_outage_reason)
        else:
            if getattr(self, "_regime_outage_alerted", False):
                self._regime_outage_alerted = False
                logger.info("Market regime recovered from outage. Alert state reset.")

        _phase = {"prep": round(time.time() - _scan_t0, 1), "load": 0.0, "detect": 0.0, "reused": 0}
        # Quiet stocks are not re-analysed every scan. A breakout needs the price to reach the range edge,
        # and the range itself only changes when a 15-minute candle closes. So a stock that was NEUTRAL
        # earlier in this same 15-minute candle, and whose live price is still well inside its range
        # (or that has no live range), keeps its result. Everything near or beyond an edge is re-checked.
        # Watch list (src/analytics/watch_list.py): only the strongest/weakest stocks vs the market get the
        # full analysis; indices, movers and anything in a trade always do. Candles are still saved for all.
        _watch = None
        try:
            from src.analytics import watch_list as _wl
            _today = get_ist_now().strftime("%Y-%m-%d")
            if getattr(self, "_avg_vol_day", None) != _today:
                self._avg_vol = self.candle_store.average_daily_volume(10)
                self._avg_vol_day = _today
            _keep = set(self.live_hold_buffer.keys()) | set(self.__dict__.get("_trend_seen", {}).keys())
            if self.paper_tracker:
                _keep |= {str(p.get("symbol")) for p in self.paper_tracker.active_positions.values()
                          if p.get("status") == "OPEN"}
            _hh = get_ist_now().strftime("%H:%M")
            _wres = _wl.build(universe, ind_quotes_map, _hh, keep=_keep, avg_volume=self._avg_vol,
                              session_fraction=_wl.session_fraction(_hh))
            _watch = _wres["symbols"]
            self.watch_list_info = {k: v for k, v in _wres.items() if k != "symbols"}
            self.watch_list_info["size"] = len(_watch) if _watch else None
        except Exception as _we:
            logger.warning(f"Watch list failed, analysing all stocks: {_we}")
            _watch = None
        _bucket = int(time.time() // 900)
        if not hasattr(self, "_eval_cache") or getattr(self, "_eval_cache_bucket", None) != _bucket:
            self._eval_cache, self._eval_cache_bucket = {}, _bucket
        for item in universe:
            ticker = item.get("yf_ticker")
            sym = item.get("symbol")
            is_priority = (sym.upper() in priority_symbols)
            try:
                if _watch is not None and sym not in _watch:
                    _old = self._eval_cache.get(sym)
                    if _old is not None:
                        _r = dict(_old)
                        _q = (ind_quotes_map.get(sym) or {}) if isinstance(ind_quotes_map, dict) else {}
                        if _q.get("ltp"):
                            _r["last_price"] = _r["live_ltp"] = round(float(_q["ltp"]), 2)
                        _r["signal_direction"] = 0
                        _r["ignition_state"] = "NOT_ON_WATCH_LIST"
                        _r["confluence_score"] = 0
                        results.append(_r)
                    _phase["skipped_watch"] = _phase.get("skipped_watch", 0) + 1
                    continue
                _c = self._eval_cache.get(sym)
                _ltp = float(((ind_quotes_map.get(sym) or {}) if isinstance(ind_quotes_map, dict) else {}).get("ltp") or 0.0)
                if (_c and _ltp > 0 and _c.get("ignition_state") == "NEUTRAL" and not _c.get("signal_direction")
                        and float(_c.get("pdl") or 0) < _ltp < float(_c.get("pdh") or 1e12)):
                    _top, _bot = float(_c.get("range_top") or 0), float(_c.get("range_bottom") or 0)
                    _atr = float(_c.get("atr_val") or 0)
                    _live_box = bool((_c.get("range_box") or {}).get("live", _c.get("has_range_box", True)))
                    # No live range = no breakout possible until a new 15m candle closes
                    if (not _live_box) or (_atr > 0 and _bot + 0.3 * _atr < _ltp < _top - 0.3 * _atr):
                        _r = dict(_c)
                        _r["last_price"] = _r["live_ltp"] = round(_ltp, 2)
                        results.append(_r)
                        _phase["reused"] += 1
                        continue
                _t = time.time()
                # Use INDmoney/CandleStore first; only allow FALLBACK_GUARD on priority symbols when broker stale > 180s
                df = self.feed.fetch_15m_candles(
                    ticker,
                    period="5d",
                    allow_fallback_guard=True,
                    broker_stale_seconds=feed_age_sec,
                    is_priority_symbol=is_priority
                )
                _q = (ind_quotes_map.get(sym) or {}) if isinstance(ind_quotes_map, dict) else {}
                # Indices: use near-month futures candles (real volume), shifted to spot terms
                if item.get("category") == "INDEX_OPTIONS":
                    try:
                        fkey = self.index_futures.keys.get(str(sym).upper())
                        fq = (ind_quotes_map.get(fkey) or {}) if fkey else {}
                        fdf = self.index_futures.spot_equivalent_df(str(sym).upper(), _q.get("ltp"), fq.get("ltp"))
                        if len(fdf) >= self.detector.min_history_bars:
                            df = fdf
                    except Exception as fut_err:
                        logger.debug(f"Index futures candles unavailable for {sym}: {fut_err}")
                if df.empty:
                    funnel_counts["removed_insufficient_history"] += 1
                    continue

                _phase["load"] += time.time() - _t
                _t = time.time()
                eval_res = self.detector.evaluate_instrument(df, dict(item, live_ltp=_q.get("ltp") or 0.0,
                                                                     book={"bid_qty": _q.get("bid_qty"), "ask_qty": _q.get("ask_qty")}))
                _phase["detect"] += time.time() - _t
                if eval_res.get("status") == "INSUFFICIENT_DATA":
                    funnel_counts["removed_insufficient_history"] += 1
                    continue
                try:
                    _bn = get_ist_now()
                    self.scan_log.add(eval_res, item.get("category", ""), _bn.strftime("%Y-%m-%d %H:") + f"{_bn.minute // 15 * 15:02d}")
                except Exception:
                    pass

                # Fallback guard rule: Any detector output using YF_FALLBACK prices must NOT create a new entry signal
                if df.attrs.get("data_source") == "YF_FALLBACK":
                    eval_res["feed_status"] = "YF_FALLBACK"
                    eval_res["signal_direction"] = 0
                    eval_res["regime_confluence"] = "VETOED (YF_FALLBACK)"
                    logger.warning(f"Symbol {sym} evaluated with YF_FALLBACK data. Blocked new entry signal.")

                # If feed is stale, tag signal STALE_FEED and block new directional signals
                if self.is_stale_feed:
                    eval_res["feed_status"] = "STALE_FEED"
                    eval_res["signal_direction"] = 0  # Block new trade signal
                    eval_res["regime_confluence"] = "VETOED (STALE_FEED)"
                
                # Fetch instantaneous live tick from INDmoney broker API cache (or fast_info fallback)
                try:
                    cached_quote = ind_quotes_map.get(sym)
                    ind_quote = cached_quote.get("ltp") if cached_quote else None
                    if ind_quote and ind_quote > 0:
                        live_p = round(float(ind_quote), 2)
                        eval_res["live_ltp"] = live_p
                        eval_res["candle_close"] = eval_res["last_price"]
                        eval_res["last_price"] = live_p
                        eval_res["price_source"] = "INDstocks Broker API"
                        if eval_res.get("range_top"):
                            r_top = eval_res["range_top"]
                            move_from_top_pct = round(((live_p - r_top) / max(1.0, r_top)) * 100.0, 2)
                            eval_res["move_from_breakout_pct"] = move_from_top_pct
                    else:
                        pass
                except Exception:
                    pass
                
                # Cross-reference with App #1 (Fail-Closed 2s Timeout)
                sig_dir = eval_res.get("signal_direction", 0)
                conf_status, conf_badge, regime_data = self.interceptor.evaluate_confluence(
                    sig_dir, item.get("category", "STOCK"), (eval_res.get("vol_pace") or eval_res.get("rvol", 1.0)), eval_res.get("confluence_score", 0)
                )
                
                # If feed is stale, override regime confluence and tag STALE_FEED
                if self.is_stale_feed:
                    eval_res["feed_status"] = "STALE_FEED"
                    eval_res["signal_direction"] = 0
                    conf_status = "VETOED (STALE_FEED)"

                eval_res["regime_confluence"] = conf_status
                eval_res["regime_badge"] = conf_badge
                # Market-trend points (max 20) on top of the detector's base score (max 80)
                if eval_res.get("signal_direction", 0) != 0:
                    regime_pts = {"APPROVED_HIGH_CONFLUENCE": 20, "APPROVED_MODERATE_CONFLUENCE": 10,
                                  "APPROVED_ISOLATED_MOMENTUM": 5, "STANDALONE_APPROVED": 0}.get(conf_status, 0)
                    eval_res["confluence_score"] = min(100, int(eval_res.get("confluence_score", 0)) + regime_pts)
                    eval_res.setdefault("points_breakdown", {})["regime_pts"] = regime_pts
                # Nifty/Sensex trades: Bank Nifty, Fin Nifty and Midcap futures must not disagree
                if item.get("category") == "INDEX_OPTIONS" and eval_res.get("signal_direction", 0) != 0:
                    try:
                        conf = self.index_futures.confirmation(int(eval_res["signal_direction"]))
                        eval_res["index_confirmation"] = conf
                        if conf["against"] >= 2:
                            eval_res["signal_direction"] = 0
                            eval_res["regime_confluence"] = "VETOED (INDICES DISAGREE)"
                            eval_res["reason"] = f"Not confirmed: Bank Nifty / Fin Nifty / Midcap trends {conf['trends']}"
                        elif conf["agree"] >= 2:
                            eval_res["confluence_score"] = min(100, int(eval_res.get("confluence_score", 0)) + 5)
                            eval_res["points_breakdown"]["index_confirm_pts"] = 5
                    except Exception as conf_err:
                        logger.debug(f"Index confirmation unavailable: {conf_err}")
                eval_res["regime_data"] = regime_data
                results.append(eval_res)
                self._eval_cache[sym] = eval_res

                # Trend continuation trades: only in a strong market trend the same way (|CTI| >= 60), approved
                # by the market gate, seen on two scans at least 60 s apart, once per stock per day.
                _st = str(eval_res.get("ignition_state") or "")
                _d = int(eval_res.get("signal_direction") or 0)
                if _st in ("TREND_SHORT", "TREND_LONG") and _d != 0:
                    _cti = float(((regime_data or {}).get("trend") or {}).get("score") or 0)
                    # Quality bar for trend trades: final score (with market points) at least 85
                    _ok = ("APPROVED" in str(eval_res.get("regime_confluence", "")) and _cti * _d >= 60
                           and not self.is_stale_feed and eval_res.get("stop_level"))
                    _tb = self.__dict__.setdefault("_trend_seen", {})
                    if not _ok:
                        _tb.pop(sym, None)
                    else:
                        _first = _tb.get(sym)
                        if not _first or _first[1] != _d:
                            _tb[sym] = (time.time(), _d)
                        elif time.time() - _first[0] >= 60:
                            _date = get_ist_now().strftime("%Y-%m-%d")
                            if not self.ledger.is_symbol_latched_today(_date, sym):
                                _act = "BUY" if _d > 0 else "SELL"
                                _sector = item.get("category", "INTRADAY_CASH")
                                _key = f"TREND_CONTINUATION_{_act}_{_sector}"
                                _cand = {
                                    "setup_name": "TREND_CONTINUATION", "setup_key": _key, "symbol": sym,
                                    "sector": _sector, "action": _act, "stage_type": "TRIGGER",
                                    "entry_price": float(eval_res.get("last_price") or 0),
                                    "stop_loss": float(eval_res["stop_level"]), "is_wide_sl": False,
                                    "rvol": float(eval_res.get("vol_pace") or eval_res.get("rvol") or 0),
                                    "regime_confluence": eval_res.get("regime_confluence"),
                                    "notes": eval_res.get("reason", ""),
                                    "confluence_score": eval_res.get("confluence_score"),
                                    "atr_val": eval_res.get("atr_val"),
                                }
                                _cand["grade"] = self.paper_tracker.get_setup_grade(_key) if self.paper_tracker else "B"
                                _cand["rank_score"] = float(eval_res.get("confluence_score") or 0)
                                candidate_triggers.append(_cand)

                # Multi-Setup Evaluation (Phase 6b) & Two-Stage Trigger Detection (Phase 5d)
                if hasattr(self, "multi_setup_engine") and self.multi_setup_engine:
                    try:
                        setups = self.multi_setup_engine.evaluate_setups(df, eval_res, item)
                        for cand in setups:
                            funnel_counts["candidates_detected"] += 1
                            if cand.get("stage_type") == "WATCH":
                                now_ts = time.time()
                                today_str = get_ist_now().strftime("%Y-%m-%d")
                                if not hasattr(self.multi_setup_engine, "daily_watch_symbols"):
                                    self.multi_setup_engine.daily_watch_symbols = {}
                                if today_str not in self.multi_setup_engine.daily_watch_symbols:
                                    self.multi_setup_engine.daily_watch_symbols[today_str] = set()

                                last_global = getattr(self.multi_setup_engine, "last_global_watch_alert_time", 0.0)
                                sym_already_watched = sym in self.multi_setup_engine.daily_watch_symbols[today_str]

                                # Max 1 per 10m overall, max 1 per symbol per day
                                if (now_ts - last_global) >= 600.0 and not sym_already_watched:
                                    self.multi_setup_engine.last_global_watch_alert_time = now_ts
                                    self.multi_setup_engine.daily_watch_symbols[today_str].add(sym)
                                    self.dispatcher.send_watch_alert(
                                        symbol=sym,
                                        setup_name=cand["setup_name"],
                                        boundary=cand["boundary"],
                                        current_price=cand["entry_price"],
                                        rvol=cand["rvol"]
                                    )
                            elif cand.get("stage_type") == "TRIGGER":
                                if cand.get("is_late"):
                                    funnel_counts["removed_late"] += 1
                                    continue
                                # A trade needs the range detector's own signal in the SAME direction (LuxAlgo
                                # live box, volume, order flow, no chasing) AND market-trend approval. PDH/ORB/
                                # VWAP/momentum setups alone never open a trade (OFSS long in a -66 downtrend).
                                _cand_dir = 1 if cand.get("action") == "BUY" else -1
                                if (int(eval_res.get("signal_direction", 0) or 0) != _cand_dir
                                        or str(eval_res.get("ignition_state", "")).startswith("TREND")  # trend trades: own route, 85+ bar
                                        or "APPROVED" not in str(eval_res.get("regime_confluence", ""))):
                                    funnel_counts["removed_regime_veto"] += 1
                                    continue
                                cand["confluence_score"] = eval_res.get("confluence_score")
                                if "VETOED" in cand.get("regime_confluence", ""):
                                    funnel_counts["removed_regime_veto"] += 1
                                    continue
                                if self.paper_tracker and sym in getattr(self.paper_tracker, "suspect_symbols", set()):
                                    funnel_counts["removed_data_suspect"] += 1
                                    continue
                                if self.is_stale_feed:
                                    funnel_counts["removed_stale_feed"] += 1
                                    continue

                                dir_int = 1 if cand.get("action") == "BUY" else -1
                                live_price = cand.get("entry_price", 0.0)
                                now_ts = time.time()

                                # Intrabar 60-Second Hold Verification (Requirement 1b)
                                # Wicks (< 60s) are suppressed to prevent false triggers; held >= 60s qualifies
                                if cand.get("is_intrabar", True):
                                    if sym not in self.live_hold_buffer:
                                        self.live_hold_buffer[sym] = (live_price, now_ts, dir_int)
                                        logger.info(f"Intrabar hold started for {sym} at {live_price:.2f}. Awaiting 60s confirmation.")
                                        continue
                                    else:
                                        init_p, init_ts, hold_dir = self.live_hold_buffer[sym]
                                        elapsed_s = now_ts - init_ts
                                        # Check if price retreated inside boundary
                                        is_still_holding = (live_price >= init_p) if dir_int > 0 else (live_price <= init_p)
                                        if not is_still_holding or hold_dir != dir_int:
                                            # 20-second wick retreated back: clear buffer, no trigger
                                            self.live_hold_buffer.pop(sym, None)
                                            continue
                                        if elapsed_s < 60.0:
                                            # Still in hold confirmation window (< 60s)
                                            continue
                                        # Confirmed >= 60 seconds hold!

                                # Check daily latch per symbol per day (Phase 5d / 2.5.4)
                                date_str = get_ist_now().strftime("%Y-%m-%d")
                                if self.ledger.is_symbol_latched_today(date_str, sym):
                                    funnel_counts["removed_latch_used"] += 1
                                    continue

                                grade = self.paper_tracker.get_setup_grade(cand["setup_key"]) if self.paper_tracker else "B"
                                cand["grade"] = grade
                                cand["rank_score"] = self.multi_setup_engine.score_candidate(cand, grade=grade)
                                cand["atr_val"] = eval_res.get("atr_val")
                                candidate_triggers.append(cand)
                    except Exception as setup_err:
                        logger.debug(f"Multi-setup evaluation notice for {sym}: {setup_err}")

                # Progressive update: dashboard refresh every 150 instruments (every 10 made the scan O(n^2))
                if len(results) % 150 == 0:
                    current_sorted = sorted(results, key=lambda x: (x.get("confluence_score", 0), abs(x.get("pct_change_pdc", 0.0))), reverse=True)
                    self.latest_scan_results = current_sorted
                    self.latest_shortlist = self.shortlist_engine.select_best_candidates(current_sorted)
                    # Display only: trades are picked once, after the FULL scan (below)
                
            except Exception as e:
                logger.error(f"Error evaluating {sym} ({ticker}): {e}")

                
        try:
            self.scan_log.flush()
        except Exception as log_err:
            logger.debug(f"Scan log flush skipped: {log_err}")

        # Default Sort: Score & Breakdown (Highest Confluence Score First)
        results.sort(key=lambda x: (x.get("confluence_score", 0), abs(x.get("pct_change_pdc", 0.0))), reverse=True)
        self.latest_scan_results = results
        self.last_scan_utc = get_utc_iso()
        self.last_scan_seconds = round(time.time() - _scan_t0, 1)
        self.last_scan_phases = {k: round(v, 1) for k, v in _phase.items()}
        logger.info(f"Universe scan finished in {self.last_scan_seconds}s ({len(results)} instruments)")

        # Evidence-based quality score (src/analytics/quality_score.py) replaces the old score on every call,
        # and only calls scoring 70+ are sent (below 70 lost money in the replay of 13 days).
        try:
            from src.analytics import quality_score as _qs
            _stats = _qs.market_stats_from_quotes(
                ind_quotes_map if isinstance(ind_quotes_map, dict) else {},
                [i.get("symbol") for i in universe if i.get("category") != "INDEX_OPTIONS"])
            if _stats.get("stocks", 0) < 50:
                _stats = _qs.market_stats(results)
            self.market_stats = _stats
            _hhmm = get_ist_now().strftime("%H:%M")
            _by_sym = {}
            for _r in results:
                _q = _qs.score(_r, _stats, _hhmm)
                if _q:
                    _r["old_score"] = _r.get("confluence_score")
                    _r["confluence_score"] = _q["score"]
                    _r["quality"] = _q
                    _by_sym[_r.get("symbol")] = _q["score"]
            _kept = []
            for _c in candidate_triggers:
                _sc = _by_sym.get(_c.get("symbol"))
                if _sc is None or _sc < 70:
                    continue
                _c["confluence_score"] = _sc
                _c["rank_score"] = float(_sc)
                _kept.append(_c)
            if len(_kept) != len(candidate_triggers):
                logger.info(f"Quality bar: {len(candidate_triggers) - len(_kept)} call(s) below 70 not sent.")
            candidate_triggers[:] = _kept
            results.sort(key=lambda x: (x.get("confluence_score", 0), abs(x.get("pct_change_pdc", 0.0))), reverse=True)
        except Exception as _e:
            logger.warning(f"Quality score failed, no calls sent this scan: {_e}")
            candidate_triggers.clear()

        # Multi-Setup Menu Selection & Paper Placement (Phase 6b, 6c)
        if is_regime_outage:
            candidate_triggers.clear()
            logger.info("SKIPPED_NO_REGIME: All new candidate triggers skipped.")

        candidate_triggers.sort(key=lambda x: x.get("rank_score", 0.0), reverse=True)
        if self.paper_tracker:
            for cand in candidate_triggers:
                if cand.get("is_wide_sl"):
                    funnel_counts["removed_wide_sl"] += 1

                opened = self.paper_tracker.open_position(
                    source_app="APP_02_STOCK_SCANNER",
                    sector=cand["sector"],
                    symbol=cand["symbol"],
                    action=cand["action"],
                    entry_price=cand["entry_price"],
                    stop_loss=cand["stop_loss"],
                    target=0.0,
                    quantity=None, # Automatically sized to 20% of virtual capital (Phase 5c)
                    notes=cand["notes"],
                    setup_key=cand["setup_key"],
                    atr_val=cand.get("atr_val"),
                    confluence_score=min(100.0, float(cand.get("confluence_score") or cand.get("rank_score") or 0.0)),
                    rvol=cand.get("rvol"),
                    grade=cand.get("grade"),
                )
                if opened:
                    funnel_counts["suggestions_opened_on_panel"] += 1
                    date_str = get_ist_now().strftime("%Y-%m-%d")
                    dir_int = 1 if cand["action"] == "BUY" else -1
                    self.ledger.try_latch_daily_breakout(date_str, cand["symbol"], dir_int, cand["entry_price"])

            funnel_counts["ntfy_triggers_sent"] = getattr(self.paper_tracker, "daily_ntfy_triggers_count", 0)
            self.paper_tracker.record_funnel_metrics(funnel_counts)
        
        # Evaluate 30-Minute Best-in-Class Shortlist
        shortlist = self.shortlist_engine.select_best_candidates(results)
        self.latest_shortlist = shortlist
        
        # Auto-ingest candidates into 24/7 Live Paper Tracker
        if not is_regime_outage:
            try:
                self.paper_tracker.ingest_shortlist(shortlist)
            except Exception as e:
                logger.error(f"Error auto-ingesting shortlist to paper tracker: {e}")
        else:
            logger.warning("SKIPPED_NO_REGIME: Paper trade ingestion skipped due to regime outage.")

        # Dispatch 30m pulse (enforcing 30m cooldown)
        self.dispatcher.send_30m_shortlist_pulse(shortlist)

        # Check fallback ratio: If >10% of tickers fell back to CandleStore in one cycle, alert via NTFY (priority, max once/hour)
        if self.feed and hasattr(self.feed, "fallback_tickers_this_cycle"):
            fb_count = len(self.feed.fallback_tickers_this_cycle)
            tot_count = max(1, len(universe))
            fb_ratio = fb_count / tot_count
            now_ts = time.time()
            if fb_ratio > 0.10 and (now_ts - getattr(self.feed, "last_fallback_alert_time", 0.0)) > 3600.0:
                self.feed.last_fallback_alert_time = now_ts
                logger.warning(f"HIGH FALLBACK RATIO: {fb_count}/{tot_count} ({fb_ratio:.1%}) tickers using CandleStore fallback.")
                for topic in self.dispatcher.topics:
                    self.dispatcher._safe_post(
                        f"https://ntfy.sh/{topic}",
                        f"Yahoo Finance degraded: {fb_count}/{tot_count} ({fb_ratio:.1%}) tickers falling back to CandleStore.",
                        {"Title": "FinPlus Feed Alert | CandleStore Fallback", "Priority": "4"},
                        alert_type="ROUTINE",
                        is_priority=True
                    )
            # Reset fallback set for next cycle
            self.feed.fallback_tickers_this_cycle.clear()
        
        logger.info(f"Completed universe scan ({len(results)} items evaluated). Shortlist updated.")
        return results

    async def _clock_dispatcher_loop(self):
        """
        Institutional State-Driven Dispatcher.
        Queries the persistent SQLite ScheduleLedger every 5 seconds.
        Ensures idempotent, guaranteed execution of all daily milestones:
        1. 09:00 AM IST: Today's Agenda (Tactical Morning Briefing)
        2. 09:30 AM IST: First Status & Explicit Trade Suggestions
        3. Every 30 mins (10:00, 10:30, 11:00, 11:30, 12:00, 12:30, 13:00, 13:30, 14:00, 14:30 IST): 30m Pulse
        4. 03:00 PM (15:00) IST: End of Trade Summary
        """
        from datetime import datetime, timezone, timedelta
        logger.info("Ledger-Driven Clock Dispatcher Loop active (5-second precision tick).")

        while self.is_running:
            try:
                ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
                date_str = ist_now.strftime("%Y-%m-%d")
                ist_now_str = ist_now.strftime("%I:%M %p IST")

                # Check for official NSE Holiday
                is_hol, hol_name = is_nse_holiday(ist_now.date())
                is_weekend = (ist_now.weekday() >= 5)

                if is_hol or is_weekend:
                    reason = f"Weekend ({ist_now.strftime('%A')})" if is_weekend else f"NSE Holiday ({hol_name})"
                    if date_str != self._last_proactive_refresh_date:
                        self._last_proactive_refresh_date = date_str
                        logger.info(f"Market closed today: {reason}")

                    if is_hol and not is_weekend:
                        slot_hol = f"{date_str}_holiday_alert"
                        if ist_now.hour >= 9 and slot_hol not in self._dispatched_slots:
                            self._dispatched_slots.add(slot_hol)
                            logger.info(f"NSE Holiday Gate: Today is {hol_name}. Dispatching holiday notice...")
                            self.dispatcher.send_holiday_notice(hol_name)
                    await asyncio.sleep(60)
                    continue

                # Weekdays only on open trading days:
                # Proactive Token Refresh at 08:45 AM IST on trading days
                if (ist_now.hour == 8 and ist_now.minute >= 45) or (ist_now.hour >= 9):
                    if self._last_proactive_refresh_date != date_str:
                        self._last_proactive_refresh_date = date_str
                        logger.info(f"08:45 IST Proactive Token Warmup triggered for trading day {date_str}...")
                        if self.indmoney_feed and self.indmoney_feed.auth_client:
                            try:
                                await asyncio.to_thread(self.indmoney_feed.auth_client.get_valid_token, auto_refresh=True)
                                logger.info("08:45 IST Proactive Token Warmup successful.")
                                self.is_stale_feed = False
                            except Exception as auth_err:
                                logger.error(f"08:45 IST Proactive Token Warmup failed: {auth_err}. Marking feed STALE_FEED.")
                                self.is_stale_feed = True

                    # Query the persistent ledger for all due milestones that haven't been completed
                    due_events = self.ledger.get_pending_due_events(ist_now)
                    for ev in due_events:
                        slot_id = ev["slot_id"]
                        
                        # Atomically claim slot in persistent ledger (prevents duplicate execution)
                        if not self.ledger.mark_in_flight(date_str, slot_id):
                            continue

                        # A message is only worth sending on time. After a restart (Render forgets the ledger)
                        # old slots like the 08:45 preflight used to fire hours late; skip anything > 15 min late.
                        try:
                            _hh, _mm = int(slot_id[:2]), int(slot_id[3:5])
                            _late = (ist_now.hour * 60 + ist_now.minute) - (_hh * 60 + _mm)
                        except Exception:
                            _late = 0
                        if _late > 15:
                            logger.info(f"Skipped late milestone {slot_id} ({_late} min late, not sent).")
                            self.ledger.mark_completed(date_str, slot_id, ist_now_str)
                            continue
                        logger.info(f"Ledger Trigger: Processing due milestone {slot_id} at {ist_now_str} (Attempt {ev['attempts'] + 1})...")
                        delivered = False
                        err_msg = None

                        try:
                            if slot_id == "09:00_AGENDA":
                                delivered = await asyncio.to_thread(
                                    self.dispatcher.send_morning_tactical_briefing,
                                    shortlist=self.latest_shortlist,
                                    force=True
                                )
                            elif slot_id == "14:00_FUNNEL_CHECK":
                                # Funnel shortfall check (Phase 6d): if trades opened < 6, alert top 3 removal reasons
                                funnel = self.paper_tracker.get_funnel_summary(date_str) if self.paper_tracker else {}
                                opened_count = funnel.get("trades_opened", 0)
                                if opened_count < 6:
                                    removal_counts = [
                                        ("Midday Freeze", funnel.get("removed_midday_freeze", 0)),
                                        ("Regime Veto", funnel.get("removed_regime_veto", 0)),
                                        ("Late Price Jump", funnel.get("removed_late", 0)),
                                        ("Insufficient History", funnel.get("removed_insufficient_history", 0)),
                                        ("Stale Feed", funnel.get("removed_stale_feed", 0)),
                                        ("Data Suspect", funnel.get("removed_data_suspect", 0)),
                                    ]
                                    removal_counts.sort(key=lambda x: x[1], reverse=True)
                                    top_3 = [r for r in removal_counts if r[1] > 0][:3]
                                    delivered = await asyncio.to_thread(
                                        self.dispatcher.send_funnel_shortfall_alert,
                                        opened_count, top_3
                                    )
                                else:
                                    delivered = True
                            elif slot_id == "18:00_WEEKLY_REPORT":
                                weekly_stats = self.paper_tracker.get_weekly_performance_report() if self.paper_tracker else {}
                                delivered = await asyncio.to_thread(
                                    self.dispatcher.send_sunday_weekly_report,
                                    weekly_stats
                                )
                            elif slot_id == "15:00_SUMMARY":
                                rej_tot = 0
                                if self.paper_tracker and hasattr(self.paper_tracker, "get_rejected_ticks_telemetry"):
                                    rej_tot = self.paper_tracker.get_rejected_ticks_telemetry().get("total_rejected_ticks", 0)
                                delivered = await asyncio.to_thread(
                                    self.dispatcher.send_end_of_trade_summary,
                                    shortlist=self.latest_shortlist,
                                    force=True,
                                    rejected_ticks_total=rej_tot
                                )
                            elif slot_id == "15:45_SELF_REPORT":
                                rej_tot = 0
                                if self.paper_tracker and hasattr(self.paper_tracker, "get_rejected_ticks_telemetry"):
                                    rej_tot = self.paper_tracker.get_rejected_ticks_telemetry().get("total_rejected_ticks", 0)
                                parity_sum = {}
                                fb_sum = self.firestore.get_telemetry() if hasattr(self, "firestore") else {}
                                delivered = await asyncio.to_thread(
                                    self.dispatcher.send_1545_self_report,
                                    rejected_ticks_total=rej_tot,
                                    force=True,
                                    parity_summary=parity_sum,
                                    firebase_summary=fb_sum
                                )
                                # Post-market candle sync to Firestore
                                if hasattr(self, "firestore") and self.firestore.is_connected:
                                    logger.info("15:45 Post-Market: Uploading daily candle history to Firestore...")
                                    asyncio.create_task(asyncio.to_thread(self.firestore.upload_all_candles_from_sqlite, self.candle_store))
                            elif slot_id == "08:30_HISTORY_BACKFILL":
                                logger.info("08:30 IST Scheduled Check: Evaluating history coverage and restoring from Firestore if needed...")
                                await self.check_and_restore_history(caller="08:30_scheduled")
                                delivered = True
                            elif slot_id == "08:45_PREFLIGHT":
                                logger.info("08:45 IST Trading Day Preflight Check: Evaluating system readiness...")
                                from src.api.server import compute_preflight_status
                                preflight_data = compute_preflight_status()
                                delivered = await asyncio.to_thread(
                                    self.dispatcher.send_preflight_ntfy,
                                    preflight_data
                                )
                            elif slot_id == "16:00_HISTORY_BACKFILL":
                                logger.info(f"16:00 Off-hours milestone reached: historical bars managed in CandleStore/Firestore.")
                                delivered = True
                            else: # All 30m Pulses (09:30, 10:00, 10:30, ...)
                                if os.getenv("SCANNER_SHORTLIST_PULSE", "0") != "1":
                                    logger.info(f"Skipped {slot_id}: SCANNER_SHORTLIST_PULSE is disabled.")
                                    delivered = True
                                else:
                                    delivered = await asyncio.to_thread(
                                        self.dispatcher.send_30m_shortlist_pulse,
                                        self.latest_shortlist,
                                        force=True
                                    )
                        except Exception as e:
                            err_msg = str(e)
                            logger.error(f"Error dispatching milestone {slot_id}: {e}")

                        if delivered:
                            self.ledger.mark_completed(date_str, slot_id, ist_now_str)
                        else:
                            self.ledger.mark_failed(date_str, slot_id, err_msg or "Dispatch returned False")

                await asyncio.sleep(5)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in Clock Dispatcher loop: {e}")
                await asyncio.sleep(10)

    async def check_and_restore_history(self, caller: str = "startup") -> Dict[str, Any]:
        """
        Evaluates history coverage across distinct tracked tickers (Requirement 0b, 0c).
        Logs timestamped steps:
        - "STARTUP coverage X%"
        - "firebase connected"
        - "restore started N symbols / finished N symbols / skipped because <reason>"
        - "backfill queued N symbols"
        Restores per-symbol: if Firestore has more bars than local database, restores that symbol.
        Yahoo backfill runs ONLY for symbols missing in Firestore AND not LISTING_TOO_NEW.
        """
        universe = self.feed.get_all_universe_items() if self.feed else []
        seen_syms = set()
        distinct_symbols = []
        for it in universe:
            sym = it.get("symbol", "").split(" ")[0].upper()
            if sym and sym not in seen_syms:
                seen_syms.add(sym)
                distinct_symbols.append(sym)

        coverage = self.candle_store.get_history_coverage(distinct_symbols, timeframe="15m", target_bars=522)
        cov_pct = coverage.get("coverage_522_pct", 0.0)
        missing = coverage.get("missing_or_short_symbols", [])

        now_ist_str = get_ist_time_str()
        logger.info(f"[{now_ist_str}] STARTUP coverage {cov_pct:.1f}% ({coverage['symbols_522_bars']['count']}/{len(distinct_symbols)} symbols)")

        fb_connected = hasattr(self, "firestore") and self.firestore.is_connected
        if fb_connected:
            logger.info(f"[{now_ist_str}] firebase connected")
        else:
            logger.info(f"[{now_ist_str}] firebase local-only mode")

        if cov_pct < 90.0:
            if fb_connected:
                logger.info(f"[{now_ist_str}] restore started {len(missing)} symbols from Firestore...")
                try:
                    restore_res = await asyncio.to_thread(
                        self.firestore.restore_all_from_firestore,
                        self.candle_store, self.paper_tracker, self.ledger
                    )
                    restored_cnt = restore_res.get("bars_restored", restore_res.get("candles_restored", 0))
                    restored_sym_cnt = restore_res.get("symbols_restored", 0)
                    fb_symbols = set(restore_res.get("firestore_symbols", []))

                    logger.info(f"[{get_ist_time_str()}] restore finished {restored_sym_cnt} symbols ({restored_cnt} bars)")
                    
                    cov_after = self.candle_store.get_history_coverage(distinct_symbols, timeframe="15m", target_bars=522)
                    cov_after_pct = cov_after.get("coverage_522_pct", 0.0)
                    missing_after = cov_after.get("missing_or_short_symbols", [])

                    # Backfill only symbols missing in Firestore AND not listing_too_new
                    needed_yahoo = [s for s in missing_after if s not in fb_symbols]

                    if cov_after_pct < 90.0:
                        if needed_yahoo:
                            logger.info(f"[{get_ist_time_str()}] backfill queued {len(needed_yahoo)} symbols (missing in Firestore and not LISTING_TOO_NEW)")
                            self.firestore.last_restore_reason = (
                                f"Restored {restored_sym_cnt} symbols from Firestore (coverage {cov_after_pct:.1f}%). "
                                f"Zero external calls needed."
                            )
                        else:
                            logger.info(f"[{get_ist_time_str()}] restore complete ({restored_sym_cnt} symbols restored from Firestore).")
                            self.firestore.last_restore_reason = (
                                f"Restored {restored_sym_cnt} symbols from Firestore (coverage {cov_after_pct:.1f}%). "
                                f"Zero external calls needed."
                            )
                    else:
                        logger.info(f"[{get_ist_time_str()}] restore complete (coverage {cov_after_pct:.1f}% >= 90.0% reached, zero external calls needed)")
                        self.firestore.last_restore_reason = (
                            f"Restored {restored_sym_cnt} symbols from Firestore: coverage reached {cov_after_pct:.1f}% >= 90.0% "
                            f"({cov_after['symbols_522_bars']['count']}/{len(distinct_symbols)} symbols). Zero external calls needed."
                        )
                    return cov_after
                except Exception as restore_err:
                    logger.error(f"Error during Firestore startup restore: {restore_err}")
                    self.firestore.last_restore_reason = f"Error during Firestore restore: {restore_err}"
            else:
                logger.info(f"[{now_ist_str}] restore skipped because firebase not connected (local-only mode)")
                if hasattr(self, "firestore"):
                    self.firestore.last_restore_reason = f"Firestore LOCAL_ONLY mode; local CandleStore active."
        else:
            skip_msg = f"coverage {cov_pct:.1f}% already >= 90.0% target ({coverage['symbols_522_bars']['count']}/{len(distinct_symbols)} distinct symbols have >= 522 bars)"
            logger.info(f"[{now_ist_str}] candle restore skipped because {skip_msg}")
            logger.info(f"[{now_ist_str}] backfill skipped (0 symbols needed)")
            if fb_connected:
                try:
                    logger.info(f"[{now_ist_str}] Restoring paper trades and schedule ledger from Firestore...")
                    await asyncio.to_thread(
                        self.firestore.restore_all_from_firestore,
                        self.candle_store, self.paper_tracker, self.ledger,
                        symbols_filter={"__NONE__"}
                    )
                    logger.info(f"[{get_ist_time_str()}] Restored paper trades and ledger milestones from Firestore.")
                except Exception as restore_err:
                    logger.warning(f"Notice restoring paper trades/ledger: {restore_err}")
            if hasattr(self, "firestore"):
                self.firestore.last_restore_reason = f"Skipped: {skip_msg}"

        return coverage

    async def run_paced_history_backfill(
        self,
        target_coverage: float = 0.90,
        chunk_size: int = 30,
        pause_seconds: float = 15.0,
        missing_symbols_override: Optional[List[str]] = None
    ):
        """Retired: history now comes from the INDstocks historical API (see sync_broker_history)."""
        logger.info("run_paced_history_backfill decommissioned in live engine. Zero external calls made.")

    async def _scanner_worker_loop(self):
        """Background universe data refresher."""
        logger.info("Scanner Data Worker Loop active.")

        # Perform initial scan in background worker so start_loop does not block clock dispatcher
        try:
            await asyncio.to_thread(self.scan_universe_now)
        except Exception as e:
            logger.error(f"Error in initial universe scan: {e}")

        while self.is_running:
            try:
                # Intraday calls are off (Dec 2026): the full scan runs once an hour (keeps candles and pages fresh)
                intraday = os.getenv("INTRADAY_CALLS", "0") == "1"
                sleep_secs = (60 if intraday else int(os.getenv("SCAN_INTERVAL_SECONDS", 3600))) if is_market_open_ist() else 180
                await asyncio.sleep(sleep_secs)
                await asyncio.to_thread(self.scan_universe_now)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in Scanner Worker loop: {e}")
                await asyncio.sleep(30)

    async def start_loop(self):
        """Launches clock dispatcher, background scanner, and live paper tracking loop concurrently."""
        self.is_running = True
        logger.info("ScannerScheduler background daemon starting...")

        # Step 1: Compute history coverage and restore from Firestore BEFORE starting scanner worker
        try:
            await self.check_and_restore_history(caller="startup")
        except Exception as e:
            logger.error(f"Error checking and restoring history at startup: {e}")

        from src.feeds import broker_lists
        broker_lists.start(self)      # lot sizes and share codes, checked with the broker every day

        # Step 2: Run loops concurrently immediately without blocking clock dispatcher or paper tracker
        await asyncio.gather(
            self._clock_dispatcher_loop(),
            self._scanner_worker_loop(),
            self.paper_tracker.start_polling_loop()
        )

    def stop_loop(self):
        self.is_running = False
        self.paper_tracker.stop_polling_loop()
