# 📑 APPLICATION CHANGELOG: FINPLUS+ STOCK & OPTIONS SCANNER (APP-02)

All notable changes to **FinPlus+ Stock & Options Ignition Scanner (APP-02)** are documented in this file.
Format adheres to [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), adhering to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased] - 2026-12-15
- 30-Dec: New card look, shared by all the apps: black page, charcoal cards, brass buttons, green cards for gains and red for losses, with an arrow so colour is not the only sign. Looks only: no figure, rule, link or page changed.
- 25-Dec, BTST: futures OI from INDstocks is shown but earns no points, because it does not match NSE's record (24-Dec: Maruti +16.69 % against NSE's +0.92 %). Each expiry's figure is in futures.by_expiry for checking. BTST_SCORE_BROKER_FUTURES=1 scores it again.
- 24-Dec, BTST backup data: a saved option OI of 0 (a missing quote) no longer counts as new positions. INDstocks' index names are listed in diag.index_names while a sector is not found.
- 25-Dec, BTST:
  - Every stock pick now says its results date, "not announced yet" or "unknown" (Arthneeti, with the page's own date). Results within 8 days take 15 points off again, as designed; that had stopped when NSE began refusing the app. MCX stays "unknown": the source has no current notices for it.
  - Open interest change now comes from INDstocks' own percentage first (it matched NSE's official closing figure for all 33 stocks on 24-Dec). Our 3:36 PM saved figures are only the backup.
  - New read-only address /api/btst/results-dates: company results dates, read once a day from Arthneeti's calendar of NSE notices. A date is never guessed.
- 23-Dec, BTST when NSE does not answer (all 34 names had no NSE data on 23-Dec):
  - NSE is asked at its new address, nseindia.in. The exact error of each failed NSE call is shown in the page data (diag.nse_errors).
  - Futures OI, the change in option OI, sector moves and India VIX come from INDstocks when NSE is silent. Points and the 60 bar are unchanged.
  - A missing market trend is asked again every minute for up to 15 minutes before picks go out without it.
  - Picks name the backup source. A day without picks says whether data was missing or the scores were simply low.
  - The daily OI save also keeps INDstocks' futures OI per expiry.
- 22-Dec, BTST open interest:
  - Build-up points now grow with the size of the OI change: full points from 3% (BTST_OI_FULL_PCT), less below. Under 1% it no longer counts as one of the agreeing signals.
  - The OI change is now futures only, all expiries added up. Before, NSE's OI-spurts figure was used, which mixes in options. That figure is now only the backup, and is flagged.
  - Missing futures OI is flagged on the page and in the Journal reason instead of silently scoring 0.
  - The futures note is no longer cut from the Journal reason when the chart gives four or more notes.
  - Closing OI is saved in the Journal every market day from 15:35, so the backup option chain (INDstocks) can judge fresh option writing. Without yesterday's figures it says so.
- 16-Dec correction: the choppy-market filter now follows only the Market Breadth app's own label (CHOPPY / CHOPPY_DIVERGENT) for the session. The daily choppiness-index condition is removed.
- Choppy-market filter for BTST: no call is validated while Nifty's daily chart is sideways (choppiness >= 61.8) or the regime is CHOPPY/SIDEWAYS (BTST_BLOCK_CHOPPY=0 turns it off). Rows then carry a no_call reason.
- Volume filter for BTST: no call unless today's volume is at least 1.3x its 20-day average (BTST_MIN_REL_VOL, 0 turns it off). Missing volume data is flagged, never guessed. Each row now shows rel_volume.
- New look: the same warm dark "ledger" theme as the Crestora Desk (IBM Plex fonts, one brass accent, green/red only for gain/loss). Colours and fonts only; no logic changed.
- The crypto chart link is removed from the header.
### Changed (fresh start)
- Crypto is switched off (embedded Delta scan and its paper trades). Set CRYPTO_ENABLED=1 to bring it back.
- Phone messages: direct posts to ntfy.sh and Pushover from this app are dropped (alert guard). Only the Trading Journal messages the phone, and it passes only Swing messages and its own Commodities, BTST and Swing trade alerts. Set PHONE_ALERTS_FROM_APP=1 to switch the guard off.

## [2.6.0] - 2026-11-13 (SHADOW MODE)

### Added
- **P0 - Configurable LuxAlgo Parameters & Shadow Comparison Matrix (`RangeDetectorEngine`, `ScannerScheduler`, `ScheduleLedger`)**:
  - Made range length, ATR length, width multiplier, and `break_window_bars` fully configurable.
  - Initialized side-by-side shadow variants: `ATR_14_W5`, `ATR_50_W5`, `ATR_100_W5` (live baseline), `ATR_500_W5`, `ATR_LEGACY_HALF` (historical half-length baseline), `ATR_100_W1`, and `ATR_100_W2`.
  - Added persistent SQLite table `range_variants` in `schedule_ledger.db` to log shadow outputs without changing live alert directives.
- **P1 - Non-Blocking Lateness Gate Metric (`ScannerScheduler`)**:
  - Implemented `MAX_CHASE_PCT = 0.70%` lateness check. Computed on breakout signals relative to range top/bottom.
  - Operates in strict **LOG-ONLY** shadow mode (`[SHADOW_LATENESS_GATE]`) without blocking live alerts, logging which signals would be filtered for upcoming parameter selection.
- **P1 - Shadow Statistics Reporting (`APIServer`, `NTFYDispatcher`, `ScheduleLedger`)**:
  - Exposed aggregate shadow variant metrics in `/api/health/deep` under the `shadow_variants` key.
  - Attached shadow variant totals and breakdown to the `15:45_SELF_REPORT` milestone.

---

## [2.5.4] - 2026-11-13

### Fixed
- **P0 - Sole Importer Architecture & YFinance Gateway (`YFinanceGateway`)**:
  - Created `src/gateway/yfinance_gateway.py` as the **sole authorized importer** of `yfinance` in the codebase.
  - Enforced mandatory reason codes: `HISTORY_BACKFILL`, `NEW_SYMBOL`, `FALLBACK_GUARD`, and `LEGACY_SCAN`.
  - Established a 250 requests/day ceiling for strict calls and 3,000 requests/day (500/hour) for legacy scan calls with persistent audit ledger table `yfinance_usage` in `data/schedule_ledger.db`.
  - Implemented an automatic 15-minute circuit breaker (`900s` pause) upon encountering any HTTP 429 rate limit.
  - Replaced all raw `yfinance` calls across `market_data_feed.py`, `live_paper_tracker.py`, `server.py`, and `ntfy_dispatcher.py` with gateway methods. Added `tests/test_v254_step3_sole_importer.py` to prevent regression.
- **P0 - Phase 2B: Firebase Firestore Persistence Layer (`FirestoreBackend`)**:
  - Replaced Render persistent disk with Firebase Firestore mirroring on the free Spark tier (50k reads/day, 20k writes/day, 1 GiB limit).
  - Single authorized external dependency: `firebase-admin>=7.8.0`. Credentials supplied strictly via `FIREBASE_CREDENTIALS_JSON` environment variable (never checked in or logged).
  - Mirrors: active & closed paper trades, virtual capital, schedule ledger, NTFY quota counter, daily breakout latches, yfinance usage, and compressed 15m candle history (one compact gzipped base64 document per symbol, ~3.5 KB each).
  - Quota guard: blocks non-essential writes at 80% (16,000 writes) and restricts writes exclusively to paper trades at 95% (19,000 writes) with NTFY alert dispatches.
  - Startup auto-restore: if local SQLite databases are empty on Render restart, restores state and candle history from Firestore prior to scanning.
  - Environment isolation: `FIREBASE_ENV_PREFIX` (`live` vs `test`) ensures test suites never mutate live Firestore collections.
- **P0 - Phase 2C: Bar Parity Recorder & Wick Capture (`BarParityRecorder`, `CandleStore`)**:
  - Added `BarParityRecorder` (`src/storage/bar_parity_recorder.py`) with SQLite tables `bar_parity` and `bar_parity_sessions` in `candles.db` to measure real-time parity between INDmoney-polled 15m bars and Yahoo bars.
  - Evaluates bar tolerances: Close within 0.1%, High/Low within 0.3%, Volume within 5.0%, and tracks missing sources (`INDMONEY_MISSING` vs `YAHOO_MISSING`).
  - Added READY rule: reports `READY TO SWITCH OFF YAHOO` only when >= 98% of scanned symbols have complete INDmoney bars and >= 99% of bars are within tolerance for 2 consecutive sessions.
  - Updated `CandleStore` with extreme wick capture: updates forming bar extremes when the quote's `day_high` or `day_low` expands inside the bar interval.
  - Added `/api/bar_parity` endpoint and integrated telemetry into `/api/health/deep` and `15:45_SELF_REPORT`.
- **P0 - Full 858-Symbol History Backfill (`scripts/backfill_history.py`)**:
  - Successfully backfilled 559,698 15m bars across all 783 unique universe symbols into SQLite `candles.db`.
  - Achieved coverage: ATR 14: 100%, ATR 50: 99.9%, ATR 100: 99.7%, ATR 500: 94.1%.
- **P0 - Scan Path Architecture: INDmoney-First with Yahoo Safety Path (`MarketDataFeed`, `ScannerScheduler`)**:
  - Implemented an **INDmoney-first** scan path where closed 15m bars are served primarily from `CandleStore` (INDmoney tick accumulator) and local SQLite cache, achieving **0 yfinance calls across healthy scan cycles**.
  - **yfinance is NOT eliminated**: The legacy Yahoo path remains intentionally active (`ENABLE_LEGACY_YAHOO_SCAN_PATH=true`) as a safety path until the Bar Parity Recorder confirms >= 98% complete INDmoney bars and >= 99% tolerance match across 2 consecutive sessions.
  - Legacy scan calls are strictly isolated with their own 3,000 requests/day budget ceiling and reason code `LEGACY_SCAN`, preventing any starvation of the scanner during session trading.
- **P0 - Fallback Guard Restrictions (`MarketDataFeed`, `ScannerScheduler`)**:
  - Restricted Yahoo live fallback strictly to scenarios where the broker is stale for > 3 minutes (180s) **AND** the symbol has an open position or is in the top-3 candidates.
  - Dataframes fetched during fallback are strictly tagged `YF_FALLBACK`.
  - Enforced that any detector output using `YF_FALLBACK` is vetoed and cannot generate new directional entry signals.
- **P1 - Scheduled Off-Hours History Backfill Runner (`ScheduleLedger`, `ScannerScheduler`)**:
  - Added `08:30_HISTORY_BACKFILL` and `16:00_HISTORY_BACKFILL` milestones to `ScheduleLedger`.
  - Fetches deeper history (60d) via gateway off-hours once per day without impacting market-hour performance or rate limits.
- **P1 - Pine Script RMA Seeding Parity (`RangeDetectorEngine`)**:
  - Replaced `ewm(adjust=False)` with exact Pine Script `ta.rma` seeding: initial value is the SMA of the first `length` true ranges, followed by recursive RMA update. Max difference against reference Pine calculation < 0.0001.
- **P1 - History Rule (`RangeDetectorEngine`)**:
  - Replaced fixed 520 minimum bars with dynamic rule: `min_history_bars = atr_len + range_len + 2`.
  - LIVE detector configured to ATR 100 as a temporary baseline pending full off-hours backfill.
- **P1 - Resolved Exit Confirmation Buffer (`LivePaperTracker`)**:
  - In-band exits execute immediately.
  - Bad ticks triggering exits are held in a 10s buffer; if confirmed by a second tick within 3% within 10s, the position closes. If unconfirmed within 10s, the buffer is discarded, the position remains open, and a warning is logged.
  - 15:00 equity and MCX cutoff square-offs always exit immediately without confirmation buffer.
- **P1 - Daily Breakout Deduplication Latch (`ScheduleLedger`, `RangeDetectorEngine`)**:
  - Added `daily_breakout_latch` SQLite table with `UNIQUE (date_str, symbol)` to mathematically prevent repeat breakout alerts for the same symbol across cycles on the same day.

---

## [2.5.3] - 2026-11-13

### Fixed
- **P0 - Reference Price Gap Reset (`LivePaperTracker`)**:
  - Added timestamp tracking of last accepted tick per symbol (`last_accepted_tick_time`).
  - If the gap since the last accepted tick exceeds 30 seconds, automatically accepts the incoming tick as the new reference price without percentage rejection and logs INFO `"reference reset after gap"`. Prevents broker cooldown or network pauses from triggering false spike rejections.
- **P0 - Unblocked Real Exits Guard (`LivePaperTracker`)**:
  - Strictly exempted stop-loss hits, target hits, and 15:00 equity / MCX cutoff square-offs from price sanity rejection.
  - Exits always execute using the latest tick; if the tick falls outside the normal sanity band, logs WARNING `"exit price outside sanity band"` while still cleanly closing the trade and persisting to the closed trade ledger.
- **P0 - Segment-Specific Sanity Bands (`LivePaperTracker`)**:
  - Implemented configurable separate limits for instrument classes:
    - Cash equities: `PRICE_SANITY_MAX_PCT_CASH` (default 15.0%).
    - Options: `PRICE_SANITY_MAX_PCT_OPTION` (default 40.0%), keeping the 3x entry premium cap.
    - MCX Commodities: `PRICE_SANITY_MAX_PCT_MCX` (default 10.0%).
- **P1 - DATA_SUSPECT Circuit Breaker Auto-Clear (`LivePaperTracker`)**:
  - Automatically clears `DATA_SUSPECT` status when 3 consecutive incoming ticks are within the sanity band of each other.
  - Emits INFO log upon setting and clearing `DATA_SUSPECT`.
  - Restricted `DATA_SUSPECT` enforcement to strictly blocking NEW trade entries; never blocks position updates or exits.
- **P1 - Daily Rejected-Tick Telemetry & 15:45 Self-Report (`LivePaperTracker`, `APIServer`, `NTFYDispatcher`, `ScheduleLedger`)**:
  - Tracks rejected tick counts per symbol per day (`daily_rejected_ticks_count`), resetting cleanly on new IST calendar dates.
  - Exposed total and per-symbol rejected-tick telemetry in `/api/health/deep` under the `rejected_ticks` key.
  - Added `15:45_SELF_REPORT` milestone to `ScheduleLedger` and `NTFYDispatcher` to report daily price sanity rejections and system health.

---

## [2.5.2] - 2026-11-13

### Fixed
- **P0 - Close Failure Rollback (`LivePaperTracker`)**:
  - Implemented transactional rollback if database insertion fails (e.g., disk full, database locked). Restores position to `active_positions` as `OPEN`, logs `ERROR` with `trade_id`, and retries close on the subsequent poll cycle.
  - Suppressed all "PAPER TRADE CLOSED" logs and alerts until `rowcount == 1`.
  - Logged duplicate inserts (`rowcount == 0`) at `DEBUG` with zero alerts.
- **P0 - Schedule Ledger Unique Constraints & IN_FLIGHT Auto-Recovery (`ScheduleLedger`)**:
  - Added strict `UNIQUE (date_str, slot_id)` constraint with `INSERT OR IGNORE`.
  - On startup and initialization, automatically resets any stuck `IN_FLIGHT` rows older than 2 minutes back to `PENDING` (maintaining the maximum 3 attempts rule).
  - Enforced that milestones marked `COMPLETED` can never be re-claimed or re-sent.
- **P1 - NTFY Tiered Hard Ceiling Quota (`NTFYDispatcher`)**:
  - Established tiered daily caps reset strictly by IST calendar date:
    - Routine alerts stop at 220.
    - Trade open and close alerts are permitted up to 240.
    - Emergency stop-loss alerts exclusively use quota slots 241 to 248.
    - Hard ceiling at 248 completely blocks all outgoing pushes and logs a single `WARNING`.
- **P1 - Decoupled Commodity (MCX) Session Cutoffs (`LivePaperTracker`, `NTFYDispatcher`)**:
  - Excluded MCX positions (e.g. `GOLDPETAL`) from the 15:00 IST equity square-off.
  - Implemented configurable MCX cutoff (default 23:15 IST) via `MCX_CUTOFF_HOUR` and `MCX_CUTOFF_MINUTE`.
  - Separated Equity and MCX reviews in the 15:00 summary dispatch.
- **P0 - Price Sanity Guard & DATA_SUSPECT Circuit Breaker (`LivePaperTracker`)**:
  - Rejects any price tick or option premium moving $> 15\%$ (configurable via `PRICE_SANITY_MAX_PCT`) from the last accepted price in a single cycle or exceeding 3x entry cap. Logs `WARNING`, skips tick, and leaves P&L untouched.
  - Automatically flags symbols with 3 consecutive rejected ticks as `DATA_SUSPECT` and blocks fresh signals.
- **P1 - Editable Holiday and Weekend Calendar (`indian_market_calendar.py`, `config/nse_holidays.json`, `ScannerScheduler`)**:
  - Created editable `config/nse_holidays.json` containing full official exchange holidays and special trading sessions (e.g. Diwali Muhurat trading).
  - Skips scheduler bulletins, 08:45 AM IST token refresh, and signal dispatches on weekends and official holidays.
  - Logs startup status line: `"Market closed today: reason"`.
- **P1 - Deep Health Diagnostics Off-Hours & Per-Subsystem Telemetry (`/api/health/deep`, `APIServer`)**:
  - Returns HTTP 200 outside market hours, weekends, and holidays with `"market_open": false`.
  - During market hours, returns HTTP 503 only if the broker feed is stale, scheduler is stalled, or token is expired.
  - Evaluates cached token expiration without issuing broker HTTP requests per health ping.
  - Exposes discrete per-subsystem health states (`scheduler`, `broker`, `feed`, `ledger`, `notifications`).
- **P2 - Yahoo Finance Exponential Backoff & CandleStore Fallback (`MarketDataFeed`, `ScannerScheduler`)**:
  - On failed or rate-limited Yahoo candle chunks, retries up to 2 times with exponential backoff (2s, 6s).
  - Seamlessly falls back to local `CandleStore` bars for affected tickers, tagging fallback tickers in scan telemetry.
  - Dispatches an emergency NTFY alert (priority, max once per hour) if $> 10\%$ of universe tickers fall back to `CandleStore`.

---

## [2.5.1] - 2026-11-13

### Fixed
- **P0 - Thread-Safe Atomic Paper Position Closure & Single-Insert Guard (`LivePaperTracker`)**:
  - Removed positions from in-memory `active_positions` under a threading lock *before* initiating database operations, eliminating race conditions during fast square-off sweeps.
  - Switched database insertion to `INSERT OR IGNORE INTO closed_paper_trades` with `cursor.rowcount == 1` validation, preventing duplicate trade entries and whole-loop aborts.
  - Wrapped each trade evaluation in `update_and_trail_positions()` in its own isolated `try/except` block to ensure an individual trade failure never stops the tracker loop.
  - Only emit `"PAPER TRADE CLOSED"` logs and dispatch NTFY close alerts if the trade row was actually inserted (`rowcount == 1`).
  - Switched 15:00 summary P&L and total realized P&L calculations to query directly from the SQLite database (`closed_paper_trades`) instead of in-memory or logged closes, fixing the exact Rs 193.05 duplicate-close overstatement.
- **P0 - Unified Token Persistence, Pre-Flight Cooldown & Single-Flight Async Lock (`INDMoneyAuthClient`, `INDMoneyLiveFeed`)**:
  - Established a single canonical token store at `config/indmoney_token.json` holding `token`, `expiry`, and `last_request_time`, synchronized across all scripts and processes.
  - Enforced client-side cooldown verification *before* every broker request; during active cooldown, cached quotes or CandleStore data are served with zero external broker calls.
  - Replaced multi-threaded 403 storm with single-flight refresh lock: the first 403 triggers TOTP refresh while all other callers wait and reuse the new credentials, retrying failed chunks once.
  - Replaced blocking `time.sleep` with `asyncio.sleep` in async refresh paths to protect the event loop.
  - Converted `INDMoneyLiveFeed` into a thread-safe singleton, eliminating dual instantiation conflicts between `ScannerScheduler` and `LivePaperTracker`.
- **P0 - Proactive Token Warmup & Feed Staleness Circuit Breaker (`ScannerScheduler`)**:
  - Added proactive 08:45 AM IST token renewal on trading weekdays to guarantee valid session tokens before the 09:15 AM market open.
  - Implemented 60-second staleness watchdog during market hours: if token refresh fails or quotes are older than 60 seconds, output is tagged `STALE_FEED`, new directional signals are blocked (`signal_direction = 0`, `regime_confluence = "VETOED (STALE_FEED)"`), and broker polling halts until cooldown expires.
- **P1 - Persistent Daily NTFY Quota & Priority Alert Bypass (`NTFYDispatcher`, `ScheduleLedger`)**:
  - Added persistent SQLite table `ntfy_daily_quota` in `data/schedule_ledger.db` tracking messages sent per date, guaranteeing message counter survival across application restarts and redeploys.
  - Enabled priority bypass for critical money-protective alerts (Stop-Loss, Trade Close, Trade Open), ensuring risk alerts are never blocked even when the 220 daily message cap is reached.
  - Exposed live `ntfy_quota` metrics (`used`, `remaining`, `cap`) in `/api/health/deep` for monitoring.
- **P2 - Safe ASCII Headers & Secrets Sanitization (`NTFYDispatcher`, `CHANGELOG.md`, `.gitignore`)**:
  - Implemented `safe_headers()` utility that scrubs non-ASCII characters from HTTP headers (forcing clean ASCII and moving emojis strictly to UTF-8 message bodies), preventing `UnicodeEncodeError: 'latin-1' codec can't encode character` crashes.
  - Sanitized hardcoded NTFY tokens and token prefixes across documentation and codebases, defaulting to the `NTFY_AUTH_TOKEN` environment variable.
  - Added `config/indmoney_token.json` and `*token*.json` to `.gitignore`.

---

## [2.5.0] - 2026-11-13

### Added
- **State-Driven Persistent Schedule Ledger (`ScheduleLedger`)**: Built persistent SQLite-backed state machine (`data/schedule_ledger.db`) for all scheduled daily market bulletins (`09:00_AGENDA`, `09:30_PULSE_FIRST`, 30m Pulses, `15:00_SUMMARY`). Replaced rigid legacy 5-minute time windows (`0 <= mm < 5`) with state tracking (`PENDING`, `IN_FLIGHT`, `COMPLETED`, `FAILED`, `EXPIRED_STALE`), guaranteeing execution even through server restarts, latency, or deployment reboots.
- **Restored Full 750-Stock Quality Cash Universe (858 Total Instruments)**: Upgraded `BroadMarketMaster` with an automated liquidity cascade that supplements liquid Mid/Smallcap equities up to exactly 750 verified cash stocks (Min Price ₹50, Min Turnover ₹15 Cr). Regenerated and bundled `config/cash_stocks_master.json`. Total tracked universe now stands at **858 instruments** (750 Cash Equities + 108 F&O Options).
- **Permanent Self-Healing Headless TOTP Broker Authentication**: Upgraded `finplus_core/auth/indmoney_client.py` with RFC 6238 TOTP auto-regeneration. On any HTTP 401/403 or token expiration, the client automatically generates a fresh 24-hour token and persists it without manual intervention. Added active 60-second cooldown sleep handling to protect against broker rate limit lockouts (`{"message":"Please wait a minute before requesting another token."}`).
- **Zero-Delay Local SQLite CandleStore & Interactive Chart Engine**: Created `CandleStore` (`data/candles.db`) that captures live INDmoney broker ticks in real-time and synthesizes them into 15m and 5m OHLCV bars. Added `/api/candles/{symbol}` and an interactive TradingView Lightweight Charts canvas at `/chart/{symbol}`, eliminating reliance on delayed public widgets.
- **Deep Health Diagnostic Endpoint (`/api/health/deep`) for UptimeRobot**: Added diagnostic endpoint probing internal scheduler loops, universe size, broker token validity, and milestone ledger states. Returns HTTP 200 when fully healthy and HTTP 503 if any core subsystem stalls, providing actionable UptimeRobot alerting.
- **Automated Institutional Pre-Flight Verification Suite**: Created `test_institutional_preflight.py` verifying 6 key acceptance criteria (broker TOTP handshake, 750 cash universe, batch quote speed < 1s, candle synthesis, ledger catch-up, and decoupled feed integration).

### Fixed
- **Non-Blocking Asynchronous Dispatcher Threading**: Wrapped synchronous `requests` calls in `_clock_dispatcher_loop` with `asyncio.to_thread`, preventing network I/O from blocking the Uvicorn/FastAPI main event loop.
- **Stale Milestone Retirement & Retry Throttling**: Added milestone retry capping (`attempts < 3`) and automatic `EXPIRED_STALE` transitions for past-session milestones (> 35 mins late), preventing infinite retries and alert flooding on server restart.

---

## [2.4.0] - 2026-11-12

### Added
- **Multi-Threaded Chunked 15m Candle Prefetching**: Replaced single-threaded 1-by-1 Yahoo Finance requests for 527 tickers with chunked multi-threaded downloads (35 tickers/chunk). Reduces full scan cycle from 7+ minutes down to ~25 seconds and completely eliminates Yahoo Finance HTTP 429 `YFRateLimitError` lockouts.
- **Full INDmoney Broker Live Quote Feed (2,782 Scrips)**: Integrated official INDstocks broker live quote API (`https://api.indstocks.com/market/quotes/full`) with automatic dynamic mapping of 2,782 NSE EQ symbols from `equity_instruments.csv`. Provides 0-delay live broker LTP, Day High/Low, and Volume during scan cycles and paper trade execution.
- **Stage-2 High-Momentum Cash Breakout Engine (ZEEL Fix)**: Relaxed the blunt 1.2% base restriction for `INTRADAY_CASH` runners exhibiting explosive volume (`RVOL >= 2.0x` or `+2.5%` move with `RVOL >= 1.4x`). Classifies rapid momentum movers as `STAGE2_MOMENTUM_RUNNER` with active institutional triggers rather than falsely disqualifying them with `AWAITING_BASE_FORMATION` (confluence score 0).
- **Isolated Outlier Momentum Exception in Regime Interceptor**: Allowed high-RVOL cash equities (`RVOL >= 2.0x` or `confluence_score >= 80`) to trigger `APPROVED_ISOLATED_MOMENTUM` even when macro index breadth is in mild chop or minor downtrend (CTI down to -15), preventing red index days from suppressing isolated runner breakouts like ZEEL (+6%).

### Fixed
- **Alphabetical Fallback Slicing in BroadMarketMaster**: Removed early loop break (`len(items) >= top_n`) on `ind_nifty500list.csv`, preventing alphabetical truncation if the online fallback is invoked.
- **Cash Standby Reason Logic in ShortlistEngine**: Fixed bug where `cash_standby_reason` always reported "Market Choppy" from the watch list even when an active cash setup (e.g. ZEEL) was approved and recommended.

---

## [2.3.0] - 2026-11-12

### Added
- **Midday Theta Freeze Gate (11:30 AM – 01:00 PM IST)**: Implemented empirical timing filter in `shortlist_engine.py`, `live_paper_tracker.py`, and `ntfy_dispatcher.py`. Analyzed past trade journals and NSE market microstructure proving 11:30–13:00 is a high-decay dead-zone (0% win-rate). Fresh option buying and cash entries are strictly paused during this window, automatically resuming for the 13:00+ European open session.
- **Two-Way Intraday Cash Trading (MIS Short Selling + Long Breakouts)**: Expanded cash equity engine to recommend active `SELL / SHORT INTRADAY (MIS)` on quality, liquid non-F&O midcaps/smallcaps breaking down below support floors on high volume with tight SL (base roof) and 1:2.2 downside targets. Fully decoupled from F&O stock options (which exclusively trade CE/PE).
- **Dedicated NTFY Token Authentication**: Integrated official Bearer token via `NTFY_AUTH_TOKEN` environment variable across all dispatches in `ntfy_dispatcher.py` and `live_paper_tracker.py`, eliminating anonymous IP rate limiting.
- **Unified 220-Message Daily Safety Cap**: Raised message allowance to 220 messages/day (safely within the 250 free daily limit), preventing HTTP 429 quota lockouts.
- **Local Dev Push Suppression**: Suppressed local duplicate NTFY pushes so only 24/7 Render Cloud dispatches to user devices, protecting quota during development.

### Fixed
- **Unthrottled Direct NTFY Calls in Paper Tracker**: Fixed bug where `live_paper_tracker.py` made raw `requests.post()` calls on trade open/close that bypassed `NTFYDispatcher` rate limiting, which caused the 09:48 AM 429 lockout.
- **MIDCAPNIFTY Option Price Modeling & Phantom ₹3L Profit**: Corrected underlying index mapping from `^NSEI` (25,340) to `NIFTY_MID_SELECT.NS` (~14,250), added hard option surge ceiling (max 3.0x entry premium), and purged corrupt ledger entries.
- **Better Stack 405 Method Not Allowed**: Added native `HEAD` HTTP method handling across all API server routes in `finplus_index_breadth` and `finplus_stock_scanner` to satisfy free-tier monitoring pings.

---

## [2.2.0] - 2026-11-11

### Added
- **Institutional Micro-Base VCP Pre-Breakout Engine**: Eradicated blunt percentage filters (e.g. barring stocks > 1.5% or > 2.5%). Added micro-base compression detection (3–6 bar consolidation, base width $\le 1.2\%$) catching pre-ignition coiling 0.1%–0.7% below resistance before the move starts.
- **Stage-2 Momentum Continuation (NETWEB Scenario)**: Support for runners already up +3% to +8% that form tight consolidation launchpads above VWAP for secondary +2% to +3% legs.
- **4-Horizon Quantitative Scoring Engine**: Independent 0–100 scorecards for Intraday, Swing, Long-term Wealth, and Penny/4H segments.
- **Windows File Lock Fault Tolerance**: Built `SafeRotatingFileHandler` in `time_and_logger.py` to gracefully handle Windows `PermissionError` [WinError 32] during rapid multithreaded log rotation.

### Fixed
- **BSE Sensex Spot Resolution**: Resolved stale 80,757 display by purging hardcoded fallbacks and verifying real-time BSE feed synchronization (82,353+).

---

## [2.1.0] - 2026-11-08

### Added
- **30-Minute Institutional Best-in-Class Shortlist Card:** Dedicated UI card on `http://127.0.0.1:8001` highlighting the #1 Best Index Option (BSE Sensex prioritized / Nifty), #1 Best Stock Option (Lot <= 500 + Reliance), and #1 Intraday Cash Stock.
- **Granular 0–100 Point System:** Every candidate evaluated receives an explicit score with a transparent breakdown:
  - Range Breakout: 35 pts
  - PDH / PDL Confluence: 30 pts
  - VWAP Alignment: 20 pts
  - Relative Volume ($RVOL \ge 1.25\times$): 15 pts
- **Automated Trend Continuation Tracking:** If the previous 30-minute recommendation is still holding above/below VWAP and maintaining structure, NTFY alerts automatically flag `🔄 TREND CONTINUATION` and advise trailing stops rather than re-buying or overtrading.
- **Strict 30-Minute NTFY Throttling:** Consolidates all signals into one periodic alert every 30 minutes (09:30, 10:00, 10:30... IST) to completely prevent alert spam and overtrading. If no candidate reaches 50+ score, dispatches `🛑 HOLD CASH`.

---

## [2.0.0] - 2026-11-08

### Added
- **Fail-Closed Veto Gate:** Integrated App #1 Air Traffic Control Interceptor (`regime_interceptor.py`) with strict 2.0-second timeout. If App #1 is down or slow, the alert is tagged `VETOED_GATE_TIMEOUT`, never `CONFIRMED`.
- **Dynamic NSE F&O Master Ingestion:** Created `fno_contract_master.py` to ingest official `https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv` at startup, resolving official NSE symbols (`INFY`, `TCS`, `MARUTI`, `RELIANCE`) and SEBI-revised lot sizes.
- **Closed-Candle Evaluation:** Sliced `df.iloc[:-1]` in `range_detector_engine.py` to evaluate strictly on completed 15m bars, eliminating phantom signals that appear and disappear mid-candle.
- **Unified CTI Confluence Rule:** Confluence verified directly against App #1's Composite Trend Index ($\ge +30$ for Calls, $\le -30$ for Puts).
- **Dual-Timezone Compliance:** Logs and internal records strictly in ISO-8601 UTC ('Z'); exchange market hours in IST (`Asia/Kolkata`).
- **Web Cockpit & Desktop Floater:** Fast modern dashboard on `http://127.0.0.1:8001` and floating HUD on `/static/floater.html`.
- **Automated Test Suite:** 5 unit and integration tests passing in `tests/test_stock_scanner.py`.

# 📑 APPLICATION CHANGELOG: FINPLUS+ STOCK & OPTIONS SCANNER (APP-02)

All notable changes to **FinPlus+ Stock & Options Ignition Scanner (APP-02)** are documented in this file.
Format adheres to [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), adhering to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased] - 2026-12-15
- 30-Dec, BTST: futures OI from INDstocks earns points again, except in the 7 days up to a monthly expiry, when it counts positions in both months. After the 29-Dec expiry it agreed with Dhan. The 60 bar is unchanged.
- 28-Dec: official 2027 NSE holidays replace the guessed ones (7 were missing, 3 wrong); 2027 MCX dates added. MCX closes at 17:00 on 1 Jan 2027 (evening session off). The data feed check turns red only after a missed hourly scan, not after 2 minutes.
- 26-Dec, no made-up numbers (Abhilash's OK of 26-Dec):
  - BTST: when INDstocks gives no volume for an option, it is no longer counted as 1. An option nobody traded today can not be picked. The four past BTST paper trades were checked: all had real volume, none was picked because of this.
  - Missing quality, value, momentum, order flow and Nifty figures earn no points and read NO DATA (they counted as 50, or got bonus points).
  - The data feed check shows when INDstocks last gave a price, and turns red when it is older than 2 minutes in market hours. The circuit check shows its real result.
  - A missing Nifty or Sensex change reads NO DATA, not +0.00%. Phone summaries no longer fall back to old Nifty figures.
  - New test file tests/test_no_made_up_numbers.py fails if any of this comes back. Backup: branch backup/before-no-made-up-numbers-2026-12-26.
### Changed (fresh start)
- Crypto is switched off (embedded Delta scan and its paper trades). Set CRYPTO_ENABLED=1 to bring it back.
- Phone messages: direct posts to ntfy.sh and Pushover from this app are dropped (alert guard). Only the Trading Journal messages the phone, and it passes only Swing messages and its own Commodities, BTST and Swing trade alerts. Set PHONE_ALERTS_FROM_APP=1 to switch the guard off.

## [Unreleased] - 2026-12-04 (BTC OPTIONS LADDER, PAPER)

### Added
- **BTC Options Ladder (`src/crypto/options_ladder/`)**: 24/7 paper bot for Delta India BTC options, own background thread.
  - Session 6 PM-5 PM IST; direction locked at 6 PM (BTC vs today's 05:30 IST open: up = calls, down = puts).
  - Even hours buy with 25% of cash left (only if open lots are not in loss); strike closest to ATM priced < $400.
  - Odd hours always sell 50% of lots, rounded up. 5 PM closes everything.
  - Stop-loss: open loss >= 50% of the money paid for open lots -> close all, then a 1-hour cool-off
    (the next hour's buy or sell is skipped), then trading resumes.
  - State mirrored to Firestore (`env/<prefix>/state/btc_options_ladder`) so Render restarts lose nothing.
  - Page `/ladder`, JSON `/api/ladder/status`. Runs on Render only by default; env `BTC_LADDER_ENABLED=1/0` forces on/off.
  - Sleep window 11 PM-7 AM IST: no buys/sells (manual trader asleep; Delta stop-loss order protects).
  - Phone alerts via Journal/Pushover: BUY (lots, contract, stop-loss price), SELL (lots), WAIT, near stop-loss (40%),
    stop-loss hit, 10:50 PM "place SL before sleep", 4:50 PM and 5 PM close-all. Quiet during sleep window.
  - Paper capital default $10 to match the real Delta balance.
  - Stop-loss tightens to 25% of money paid once lots are added (2nd buy onwards); back to 50% when flat.
    Near-SL warning at 80% of the way to the stop. Stop-loss checked every 20 s, independent of the hourly actions.
  - A message every action hour, also when skipped (sleep window, cool-off, in loss, no strike, nothing to sell),
    and every message ends with the exact stop-loss: %, max loss in $, Delta stop price, lots.
- **REAL account mode** (`real_account.py`): with env `LADDER_DELTA_API_KEY` / `LADDER_DELTA_API_SECRET` (read-only key)
  the ladder watches your real Delta BTC option positions and cash instead of a paper book. It places no orders:
  every buy/sell is a phone suggestion sized from your real balance/lots; confirms the exact stop-loss after each fill;
  stop-loss hit -> alert, repeated every 5 min until you close; hourly alert if Delta refuses the key.
- Delta whitelists only Indian IPs (also for read-only keys), so REAL mode runs on the laptop: ladder reads
  `LADDER_DELTA_API_KEY/SECRET` and `BTC_LADDER_ENABLED` from `D:\\AI_APPS\\config\\.env`, and sends its own phone
  alerts from the laptop (other scanner laptop messages stay muted). Set `BTC_LADDER_ENABLED=0` on Render.
- Paper capital set to $6.18 (real Delta balance); changing PAPER_CAPITAL_USD resets paper cash when no lots are held.
- Strike search: keeps moving out of the money (up to 50 strikes) and takes the closest strike under $400
  (was only 3 strikes, so near-the-money strikes were all above $400 and every buy was skipped).
- Tests: `tests/test_btc_options_ladder.py` (36).
- Fixes (review 4 Dec): 5 PM exit keeps retrying (paper) if a quote is missing instead of ending the session
  with lots still open; `/ladder` and `/api/ladder/status` show the Delta error instead of a 500 when the real
  account can't be read; the 5-minute "STILL OPEN - CLOSE NOW" repeat carries the time, so the Journal's
  30-minute duplicate filter no longer swallows it. Tests: 39.

## [2.6.0] - 2026-11-13 (SHADOW MODE)

### Added
- **P0 - Configurable LuxAlgo Parameters & Shadow Comparison Matrix (`RangeDetectorEngine`, `ScannerScheduler`, `ScheduleLedger`)**:
  - Made range length, ATR length, width multiplier, and `break_window_bars` fully configurable.
  - Initialized side-by-side shadow variants: `ATR_14_W5`, `ATR_50_W5`, `ATR_100_W5` (live baseline), `ATR_500_W5`, `ATR_LEGACY_HALF` (historical half-length baseline), `ATR_100_W1`, and `ATR_100_W2`.
  - Added persistent SQLite table `range_variants` in `schedule_ledger.db` to log shadow outputs without changing live alert directives.
- **P1 - Non-Blocking Lateness Gate Metric (`ScannerScheduler`)**:
  - Implemented `MAX_CHASE_PCT = 0.70%` lateness check. Computed on breakout signals relative to range top/bottom.
  - Operates in strict **LOG-ONLY** shadow mode (`[SHADOW_LATENESS_GATE]`) without blocking live alerts, logging which signals would be filtered for upcoming parameter selection.
- **P1 - Shadow Statistics Reporting (`APIServer`, `NTFYDispatcher`, `ScheduleLedger`)**:
  - Exposed aggregate shadow variant metrics in `/api/health/deep` under the `shadow_variants` key.
  - Attached shadow variant totals and breakdown to the `15:45_SELF_REPORT` milestone.

---

## [2.5.4] - 2026-11-13

### Fixed
- **P0 - Sole Importer Architecture & YFinance Gateway (`YFinanceGateway`)**:
  - Created `src/gateway/yfinance_gateway.py` as the **sole authorized importer** of `yfinance` in the codebase.
  - Enforced mandatory reason codes: `HISTORY_BACKFILL`, `NEW_SYMBOL`, `FALLBACK_GUARD`, and `LEGACY_SCAN`.
  - Established a 250 requests/day ceiling for strict calls and 3,000 requests/day (500/hour) for legacy scan calls with persistent audit ledger table `yfinance_usage` in `data/schedule_ledger.db`.
  - Implemented an automatic 15-minute circuit breaker (`900s` pause) upon encountering any HTTP 429 rate limit.
  - Replaced all raw `yfinance` calls across `market_data_feed.py`, `live_paper_tracker.py`, `server.py`, and `ntfy_dispatcher.py` with gateway methods. Added `tests/test_v254_step3_sole_importer.py` to prevent regression.
- **P0 - Phase 2B: Firebase Firestore Persistence Layer (`FirestoreBackend`)**:
  - Replaced Render persistent disk with Firebase Firestore mirroring on the free Spark tier (50k reads/day, 20k writes/day, 1 GiB limit).
  - Single authorized external dependency: `firebase-admin>=7.8.0`. Credentials supplied strictly via `FIREBASE_CREDENTIALS_JSON` environment variable (never checked in or logged).
  - Mirrors: active & closed paper trades, virtual capital, schedule ledger, NTFY quota counter, daily breakout latches, yfinance usage, and compressed 15m candle history (one compact gzipped base64 document per symbol, ~3.5 KB each).
  - Quota guard: blocks non-essential writes at 80% (16,000 writes) and restricts writes exclusively to paper trades at 95% (19,000 writes) with NTFY alert dispatches.
  - Startup auto-restore: if local SQLite databases are empty on Render restart, restores state and candle history from Firestore prior to scanning.
  - Environment isolation: `FIREBASE_ENV_PREFIX` (`live` vs `test`) ensures test suites never mutate live Firestore collections.
- **P0 - Phase 2C: Bar Parity Recorder & Wick Capture (`BarParityRecorder`, `CandleStore`)**:
  - Added `BarParityRecorder` (`src/storage/bar_parity_recorder.py`) with SQLite tables `bar_parity` and `bar_parity_sessions` in `candles.db` to measure real-time parity between INDmoney-polled 15m bars and Yahoo bars.
  - Evaluates bar tolerances: Close within 0.1%, High/Low within 0.3%, Volume within 5.0%, and tracks missing sources (`INDMONEY_MISSING` vs `YAHOO_MISSING`).
  - Added READY rule: reports `READY TO SWITCH OFF YAHOO` only when >= 98% of scanned symbols have complete INDmoney bars and >= 99% of bars are within tolerance for 2 consecutive sessions.
  - Updated `CandleStore` with extreme wick capture: updates forming bar extremes when the quote's `day_high` or `day_low` expands inside the bar interval.
  - Added `/api/bar_parity` endpoint and integrated telemetry into `/api/health/deep` and `15:45_SELF_REPORT`.
- **P0 - Full 858-Symbol History Backfill (`scripts/backfill_history.py`)**:
  - Successfully backfilled 559,698 15m bars across all 783 unique universe symbols into SQLite `candles.db`.
  - Achieved coverage: ATR 14: 100%, ATR 50: 99.9%, ATR 100: 99.7%, ATR 500: 94.1%.
- **P0 - Scan Path Architecture: INDmoney-First with Yahoo Safety Path (`MarketDataFeed`, `ScannerScheduler`)**:
  - Implemented an **INDmoney-first** scan path where closed 15m bars are served primarily from `CandleStore` (INDmoney tick accumulator) and local SQLite cache, achieving **0 yfinance calls across healthy scan cycles**.
  - **yfinance is NOT eliminated**: The legacy Yahoo path remains intentionally active (`ENABLE_LEGACY_YAHOO_SCAN_PATH=true`) as a safety path until the Bar Parity Recorder confirms >= 98% complete INDmoney bars and >= 99% tolerance match across 2 consecutive sessions.
  - Legacy scan calls are strictly isolated with their own 3,000 requests/day budget ceiling and reason code `LEGACY_SCAN`, preventing any starvation of the scanner during session trading.
- **P0 - Fallback Guard Restrictions (`MarketDataFeed`, `ScannerScheduler`)**:
  - Restricted Yahoo live fallback strictly to scenarios where the broker is stale for > 3 minutes (180s) **AND** the symbol has an open position or is in the top-3 candidates.
  - Dataframes fetched during fallback are strictly tagged `YF_FALLBACK`.
  - Enforced that any detector output using `YF_FALLBACK` is vetoed and cannot generate new directional entry signals.
- **P1 - Scheduled Off-Hours History Backfill Runner (`ScheduleLedger`, `ScannerScheduler`)**:
  - Added `08:30_HISTORY_BACKFILL` and `16:00_HISTORY_BACKFILL` milestones to `ScheduleLedger`.
  - Fetches deeper history (60d) via gateway off-hours once per day without impacting market-hour performance or rate limits.
- **P1 - Pine Script RMA Seeding Parity (`RangeDetectorEngine`)**:
  - Replaced `ewm(adjust=False)` with exact Pine Script `ta.rma` seeding: initial value is the SMA of the first `length` true ranges, followed by recursive RMA update. Max difference against reference Pine calculation < 0.0001.
- **P1 - History Rule (`RangeDetectorEngine`)**:
  - Replaced fixed 520 minimum bars with dynamic rule: `min_history_bars = atr_len + range_len + 2`.
  - LIVE detector configured to ATR 100 as a temporary baseline pending full off-hours backfill.
- **P1 - Resolved Exit Confirmation Buffer (`LivePaperTracker`)**:
  - In-band exits execute immediately.
  - Bad ticks triggering exits are held in a 10s buffer; if confirmed by a second tick within 3% within 10s, the position closes. If unconfirmed within 10s, the buffer is discarded, the position remains open, and a warning is logged.
  - 15:00 equity and MCX cutoff square-offs always exit immediately without confirmation buffer.
- **P1 - Daily Breakout Deduplication Latch (`ScheduleLedger`, `RangeDetectorEngine`)**:
  - Added `daily_breakout_latch` SQLite table with `UNIQUE (date_str, symbol)` to mathematically prevent repeat breakout alerts for the same symbol across cycles on the same day.

---

## [2.5.3] - 2026-11-13

### Fixed
- **P0 - Reference Price Gap Reset (`LivePaperTracker`)**:
  - Added timestamp tracking of last accepted tick per symbol (`last_accepted_tick_time`).
  - If the gap since the last accepted tick exceeds 30 seconds, automatically accepts the incoming tick as the new reference price without percentage rejection and logs INFO `"reference reset after gap"`. Prevents broker cooldown or network pauses from triggering false spike rejections.
- **P0 - Unblocked Real Exits Guard (`LivePaperTracker`)**:
  - Strictly exempted stop-loss hits, target hits, and 15:00 equity / MCX cutoff square-offs from price sanity rejection.
  - Exits always execute using the latest tick; if the tick falls outside the normal sanity band, logs WARNING `"exit price outside sanity band"` while still cleanly closing the trade and persisting to the closed trade ledger.
- **P0 - Segment-Specific Sanity Bands (`LivePaperTracker`)**:
  - Implemented configurable separate limits for instrument classes:
    - Cash equities: `PRICE_SANITY_MAX_PCT_CASH` (default 15.0%).
    - Options: `PRICE_SANITY_MAX_PCT_OPTION` (default 40.0%), keeping the 3x entry premium cap.
    - MCX Commodities: `PRICE_SANITY_MAX_PCT_MCX` (default 10.0%).
- **P1 - DATA_SUSPECT Circuit Breaker Auto-Clear (`LivePaperTracker`)**:
  - Automatically clears `DATA_SUSPECT` status when 3 consecutive incoming ticks are within the sanity band of each other.
  - Emits INFO log upon setting and clearing `DATA_SUSPECT`.
  - Restricted `DATA_SUSPECT` enforcement to strictly blocking NEW trade entries; never blocks position updates or exits.
- **P1 - Daily Rejected-Tick Telemetry & 15:45 Self-Report (`LivePaperTracker`, `APIServer`, `NTFYDispatcher`, `ScheduleLedger`)**:
  - Tracks rejected tick counts per symbol per day (`daily_rejected_ticks_count`), resetting cleanly on new IST calendar dates.
  - Exposed total and per-symbol rejected-tick telemetry in `/api/health/deep` under the `rejected_ticks` key.
  - Added `15:45_SELF_REPORT` milestone to `ScheduleLedger` and `NTFYDispatcher` to report daily price sanity rejections and system health.

---

## [2.5.2] - 2026-11-13

### Fixed
- **P0 - Close Failure Rollback (`LivePaperTracker`)**:
  - Implemented transactional rollback if database insertion fails (e.g., disk full, database locked). Restores position to `active_positions` as `OPEN`, logs `ERROR` with `trade_id`, and retries close on the subsequent poll cycle.
  - Suppressed all "PAPER TRADE CLOSED" logs and alerts until `rowcount == 1`.
  - Logged duplicate inserts (`rowcount == 0`) at `DEBUG` with zero alerts.
- **P0 - Schedule Ledger Unique Constraints & IN_FLIGHT Auto-Recovery (`ScheduleLedger`)**:
  - Added strict `UNIQUE (date_str, slot_id)` constraint with `INSERT OR IGNORE`.
  - On startup and initialization, automatically resets any stuck `IN_FLIGHT` rows older than 2 minutes back to `PENDING` (maintaining the maximum 3 attempts rule).
  - Enforced that milestones marked `COMPLETED` can never be re-claimed or re-sent.
- **P1 - NTFY Tiered Hard Ceiling Quota (`NTFYDispatcher`)**:
  - Established tiered daily caps reset strictly by IST calendar date:
    - Routine alerts stop at 220.
    - Trade open and close alerts are permitted up to 240.
    - Emergency stop-loss alerts exclusively use quota slots 241 to 248.
    - Hard ceiling at 248 completely blocks all outgoing pushes and logs a single `WARNING`.
- **P1 - Decoupled Commodity (MCX) Session Cutoffs (`LivePaperTracker`, `NTFYDispatcher`)**:
  - Excluded MCX positions (e.g. `GOLDPETAL`) from the 15:00 IST equity square-off.
  - Implemented configurable MCX cutoff (default 23:15 IST) via `MCX_CUTOFF_HOUR` and `MCX_CUTOFF_MINUTE`.
  - Separated Equity and MCX reviews in the 15:00 summary dispatch.
- **P0 - Price Sanity Guard & DATA_SUSPECT Circuit Breaker (`LivePaperTracker`)**:
  - Rejects any price tick or option premium moving $> 15\%$ (configurable via `PRICE_SANITY_MAX_PCT`) from the last accepted price in a single cycle or exceeding 3x entry cap. Logs `WARNING`, skips tick, and leaves P&L untouched.
  - Automatically flags symbols with 3 consecutive rejected ticks as `DATA_SUSPECT` and blocks fresh signals.
- **P1 - Editable Holiday and Weekend Calendar (`indian_market_calendar.py`, `config/nse_holidays.json`, `ScannerScheduler`)**:
  - Created editable `config/nse_holidays.json` containing full official exchange holidays and special trading sessions (e.g. Diwali Muhurat trading).
  - Skips scheduler bulletins, 08:45 AM IST token refresh, and signal dispatches on weekends and official holidays.
  - Logs startup status line: `"Market closed today: reason"`.
- **P1 - Deep Health Diagnostics Off-Hours & Per-Subsystem Telemetry (`/api/health/deep`, `APIServer`)**:
  - Returns HTTP 200 outside market hours, weekends, and holidays with `"market_open": false`.
  - During market hours, returns HTTP 503 only if the broker feed is stale, scheduler is stalled, or token is expired.
  - Evaluates cached token expiration without issuing broker HTTP requests per health ping.
  - Exposes discrete per-subsystem health states (`scheduler`, `broker`, `feed`, `ledger`, `notifications`).
- **P2 - Yahoo Finance Exponential Backoff & CandleStore Fallback (`MarketDataFeed`, `ScannerScheduler`)**:
  - On failed or rate-limited Yahoo candle chunks, retries up to 2 times with exponential backoff (2s, 6s).
  - Seamlessly falls back to local `CandleStore` bars for affected tickers, tagging fallback tickers in scan telemetry.
  - Dispatches an emergency NTFY alert (priority, max once per hour) if $> 10\%$ of universe tickers fall back to `CandleStore`.

---

## [2.5.1] - 2026-11-13

### Fixed
- **P0 - Thread-Safe Atomic Paper Position Closure & Single-Insert Guard (`LivePaperTracker`)**:
  - Removed positions from in-memory `active_positions` under a threading lock *before* initiating database operations, eliminating race conditions during fast square-off sweeps.
  - Switched database insertion to `INSERT OR IGNORE INTO closed_paper_trades` with `cursor.rowcount == 1` validation, preventing duplicate trade entries and whole-loop aborts.
  - Wrapped each trade evaluation in `update_and_trail_positions()` in its own isolated `try/except` block to ensure an individual trade failure never stops the tracker loop.
  - Only emit `"PAPER TRADE CLOSED"` logs and dispatch NTFY close alerts if the trade row was actually inserted (`rowcount == 1`).
  - Switched 15:00 summary P&L and total realized P&L calculations to query directly from the SQLite database (`closed_paper_trades`) instead of in-memory or logged closes, fixing the exact Rs 193.05 duplicate-close overstatement.
- **P0 - Unified Token Persistence, Pre-Flight Cooldown & Single-Flight Async Lock (`INDMoneyAuthClient`, `INDMoneyLiveFeed`)**:
  - Established a single canonical token store at `config/indmoney_token.json` holding `token`, `expiry`, and `last_request_time`, synchronized across all scripts and processes.
  - Enforced client-side cooldown verification *before* every broker request; during active cooldown, cached quotes or CandleStore data are served with zero external broker calls.
  - Replaced multi-threaded 403 storm with single-flight refresh lock: the first 403 triggers TOTP refresh while all other callers wait and reuse the new credentials, retrying failed chunks once.
  - Replaced blocking `time.sleep` with `asyncio.sleep` in async refresh paths to protect the event loop.
  - Converted `INDMoneyLiveFeed` into a thread-safe singleton, eliminating dual instantiation conflicts between `ScannerScheduler` and `LivePaperTracker`.
- **P0 - Proactive Token Warmup & Feed Staleness Circuit Breaker (`ScannerScheduler`)**:
  - Added proactive 08:45 AM IST token renewal on trading weekdays to guarantee valid session tokens before the 09:15 AM market open.
  - Implemented 60-second staleness watchdog during market hours: if token refresh fails or quotes are older than 60 seconds, output is tagged `STALE_FEED`, new directional signals are blocked (`signal_direction = 0`, `regime_confluence = "VETOED (STALE_FEED)"`), and broker polling halts until cooldown expires.
- **P1 - Persistent Daily NTFY Quota & Priority Alert Bypass (`NTFYDispatcher`, `ScheduleLedger`)**:
  - Added persistent SQLite table `ntfy_daily_quota` in `data/schedule_ledger.db` tracking messages sent per date, guaranteeing message counter survival across application restarts and redeploys.
  - Enabled priority bypass for critical money-protective alerts (Stop-Loss, Trade Close, Trade Open), ensuring risk alerts are never blocked even when the 220 daily message cap is reached.
  - Exposed live `ntfy_quota` metrics (`used`, `remaining`, `cap`) in `/api/health/deep` for monitoring.
- **P2 - Safe ASCII Headers & Secrets Sanitization (`NTFYDispatcher`, `CHANGELOG.md`, `.gitignore`)**:
  - Implemented `safe_headers()` utility that scrubs non-ASCII characters from HTTP headers (forcing clean ASCII and moving emojis strictly to UTF-8 message bodies), preventing `UnicodeEncodeError: 'latin-1' codec can't encode character` crashes.
  - Sanitized hardcoded NTFY tokens and token prefixes across documentation and codebases, defaulting to the `NTFY_AUTH_TOKEN` environment variable.
  - Added `config/indmoney_token.json` and `*token*.json` to `.gitignore`.

---

## [2.5.0] - 2026-11-13

### Added
- **State-Driven Persistent Schedule Ledger (`ScheduleLedger`)**: Built persistent SQLite-backed state machine (`data/schedule_ledger.db`) for all scheduled daily market bulletins (`09:00_AGENDA`, `09:30_PULSE_FIRST`, 30m Pulses, `15:00_SUMMARY`). Replaced rigid legacy 5-minute time windows (`0 <= mm < 5`) with state tracking (`PENDING`, `IN_FLIGHT`, `COMPLETED`, `FAILED`, `EXPIRED_STALE`), guaranteeing execution even through server restarts, latency, or deployment reboots.
- **Restored Full 750-Stock Quality Cash Universe (858 Total Instruments)**: Upgraded `BroadMarketMaster` with an automated liquidity cascade that supplements liquid Mid/Smallcap equities up to exactly 750 verified cash stocks (Min Price ₹50, Min Turnover ₹15 Cr). Regenerated and bundled `config/cash_stocks_master.json`. Total tracked universe now stands at **858 instruments** (750 Cash Equities + 108 F&O Options).
- **Permanent Self-Healing Headless TOTP Broker Authentication**: Upgraded `finplus_core/auth/indmoney_client.py` with RFC 6238 TOTP auto-regeneration. On any HTTP 401/403 or token expiration, the client automatically generates a fresh 24-hour token and persists it without manual intervention. Added active 60-second cooldown sleep handling to protect against broker rate limit lockouts (`{"message":"Please wait a minute before requesting another token."}`).
- **Zero-Delay Local SQLite CandleStore & Interactive Chart Engine**: Created `CandleStore` (`data/candles.db`) that captures live INDmoney broker ticks in real-time and synthesizes them into 15m and 5m OHLCV bars. Added `/api/candles/{symbol}` and an interactive TradingView Lightweight Charts canvas at `/chart/{symbol}`, eliminating reliance on delayed public widgets.
- **Deep Health Diagnostic Endpoint (`/api/health/deep`) for UptimeRobot**: Added diagnostic endpoint probing internal scheduler loops, universe size, broker token validity, and milestone ledger states. Returns HTTP 200 when fully healthy and HTTP 503 if any core subsystem stalls, providing actionable UptimeRobot alerting.
- **Automated Institutional Pre-Flight Verification Suite**: Created `test_institutional_preflight.py` verifying 6 key acceptance criteria (broker TOTP handshake, 750 cash universe, batch quote speed < 1s, candle synthesis, ledger catch-up, and decoupled feed integration).

### Fixed
- **Non-Blocking Asynchronous Dispatcher Threading**: Wrapped synchronous `requests` calls in `_clock_dispatcher_loop` with `asyncio.to_thread`, preventing network I/O from blocking the Uvicorn/FastAPI main event loop.
- **Stale Milestone Retirement & Retry Throttling**: Added milestone retry capping (`attempts < 3`) and automatic `EXPIRED_STALE` transitions for past-session milestones (> 35 mins late), preventing infinite retries and alert flooding on server restart.

---

## [2.4.0] - 2026-11-12

### Added
- **Multi-Threaded Chunked 15m Candle Prefetching**: Replaced single-threaded 1-by-1 Yahoo Finance requests for 527 tickers with chunked multi-threaded downloads (35 tickers/chunk). Reduces full scan cycle from 7+ minutes down to ~25 seconds and completely eliminates Yahoo Finance HTTP 429 `YFRateLimitError` lockouts.
- **Full INDmoney Broker Live Quote Feed (2,782 Scrips)**: Integrated official INDstocks broker live quote API (`https://api.indstocks.com/market/quotes/full`) with automatic dynamic mapping of 2,782 NSE EQ symbols from `equity_instruments.csv`. Provides 0-delay live broker LTP, Day High/Low, and Volume during scan cycles and paper trade execution.
- **Stage-2 High-Momentum Cash Breakout Engine (ZEEL Fix)**: Relaxed the blunt 1.2% base restriction for `INTRADAY_CASH` runners exhibiting explosive volume (`RVOL >= 2.0x` or `+2.5%` move with `RVOL >= 1.4x`). Classifies rapid momentum movers as `STAGE2_MOMENTUM_RUNNER` with active institutional triggers rather than falsely disqualifying them with `AWAITING_BASE_FORMATION` (confluence score 0).
- **Isolated Outlier Momentum Exception in Regime Interceptor**: Allowed high-RVOL cash equities (`RVOL >= 2.0x` or `confluence_score >= 80`) to trigger `APPROVED_ISOLATED_MOMENTUM` even when macro index breadth is in mild chop or minor downtrend (CTI down to -15), preventing red index days from suppressing isolated runner breakouts like ZEEL (+6%).

### Fixed
- **Alphabetical Fallback Slicing in BroadMarketMaster**: Removed early loop break (`len(items) >= top_n`) on `ind_nifty500list.csv`, preventing alphabetical truncation if the online fallback is invoked.
- **Cash Standby Reason Logic in ShortlistEngine**: Fixed bug where `cash_standby_reason` always reported "Market Choppy" from the watch list even when an active cash setup (e.g. ZEEL) was approved and recommended.

---

## [2.3.0] - 2026-11-12

### Added
- **Midday Theta Freeze Gate (11:30 AM – 01:00 PM IST)**: Implemented empirical timing filter in `shortlist_engine.py`, `live_paper_tracker.py`, and `ntfy_dispatcher.py`. Analyzed past trade journals and NSE market microstructure proving 11:30–13:00 is a high-decay dead-zone (0% win-rate). Fresh option buying and cash entries are strictly paused during this window, automatically resuming for the 13:00+ European open session.
- **Two-Way Intraday Cash Trading (MIS Short Selling + Long Breakouts)**: Expanded cash equity engine to recommend active `SELL / SHORT INTRADAY (MIS)` on quality, liquid non-F&O midcaps/smallcaps breaking down below support floors on high volume with tight SL (base roof) and 1:2.2 downside targets. Fully decoupled from F&O stock options (which exclusively trade CE/PE).
- **Dedicated NTFY Token Authentication**: Integrated official Bearer token via `NTFY_AUTH_TOKEN` environment variable across all dispatches in `ntfy_dispatcher.py` and `live_paper_tracker.py`, eliminating anonymous IP rate limiting.
- **Unified 220-Message Daily Safety Cap**: Raised message allowance to 220 messages/day (safely within the 250 free daily limit), preventing HTTP 429 quota lockouts.
- **Local Dev Push Suppression**: Suppressed local duplicate NTFY pushes so only 24/7 Render Cloud dispatches to user devices, protecting quota during development.

### Fixed
- **Unthrottled Direct NTFY Calls in Paper Tracker**: Fixed bug where `live_paper_tracker.py` made raw `requests.post()` calls on trade open/close that bypassed `NTFYDispatcher` rate limiting, which caused the 09:48 AM 429 lockout.
- **MIDCAPNIFTY Option Price Modeling & Phantom ₹3L Profit**: Corrected underlying index mapping from `^NSEI` (25,340) to `NIFTY_MID_SELECT.NS` (~14,250), added hard option surge ceiling (max 3.0x entry premium), and purged corrupt ledger entries.
- **Better Stack 405 Method Not Allowed**: Added native `HEAD` HTTP method handling across all API server routes in `finplus_index_breadth` and `finplus_stock_scanner` to satisfy free-tier monitoring pings.

---

## [2.2.0] - 2026-11-11

### Added
- **Institutional Micro-Base VCP Pre-Breakout Engine**: Eradicated blunt percentage filters (e.g. barring stocks > 1.5% or > 2.5%). Added micro-base compression detection (3–6 bar consolidation, base width $\le 1.2\%$) catching pre-ignition coiling 0.1%–0.7% below resistance before the move starts.
- **Stage-2 Momentum Continuation (NETWEB Scenario)**: Support for runners already up +3% to +8% that form tight consolidation launchpads above VWAP for secondary +2% to +3% legs.
- **4-Horizon Quantitative Scoring Engine**: Independent 0–100 scorecards for Intraday, Swing, Long-term Wealth, and Penny/4H segments.
- **Windows File Lock Fault Tolerance**: Built `SafeRotatingFileHandler` in `time_and_logger.py` to gracefully handle Windows `PermissionError` [WinError 32] during rapid multithreaded log rotation.

### Fixed
- **BSE Sensex Spot Resolution**: Resolved stale 80,757 display by purging hardcoded fallbacks and verifying real-time BSE feed synchronization (82,353+).

---

## [2.1.0] - 2026-11-08

### Added
- **30-Minute Institutional Best-in-Class Shortlist Card:** Dedicated UI card on `http://127.0.0.1:8001` highlighting the #1 Best Index Option (BSE Sensex prioritized / Nifty), #1 Best Stock Option (Lot <= 500 + Reliance), and #1 Intraday Cash Stock.
- **Granular 0–100 Point System:** Every candidate evaluated receives an explicit score with a transparent breakdown:
  - Range Breakout: 35 pts
  - PDH / PDL Confluence: 30 pts
  - VWAP Alignment: 20 pts
  - Relative Volume ($RVOL \ge 1.25\times$): 15 pts
- **Automated Trend Continuation Tracking:** If the previous 30-minute recommendation is still holding above/below VWAP and maintaining structure, NTFY alerts automatically flag `🔄 TREND CONTINUATION` and advise trailing stops rather than re-buying or overtrading.
- **Strict 30-Minute NTFY Throttling:** Consolidates all signals into one periodic alert every 30 minutes (09:30, 10:00, 10:30... IST) to completely prevent alert spam and overtrading. If no candidate reaches 50+ score, dispatches `🛑 HOLD CASH`.

---

## [2.0.0] - 2026-11-08

### Added
- **Fail-Closed Veto Gate:** Integrated App #1 Air Traffic Control Interceptor (`regime_interceptor.py`) with strict 2.0-second timeout. If App #1 is down or slow, the alert is tagged `VETOED_GATE_TIMEOUT`, never `CONFIRMED`.
- **Dynamic NSE F&O Master Ingestion:** Created `fno_contract_master.py` to ingest official `https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv` at startup, resolving official NSE symbols (`INFY`, `TCS`, `MARUTI`, `RELIANCE`) and SEBI-revised lot sizes.
- **Closed-Candle Evaluation:** Sliced `df.iloc[:-1]` in `range_detector_engine.py` to evaluate strictly on completed 15m bars, eliminating phantom signals that appear and disappear mid-candle.
- **Unified CTI Confluence Rule:** Confluence verified directly against App #1's Composite Trend Index ($\ge +30$ for Calls, $\le -30$ for Puts).
- **Dual-Timezone Compliance:** Logs and internal records strictly in ISO-8601 UTC ('Z'); exchange market hours in IST (`Asia/Kolkata`).
- **Web Cockpit & Desktop Floater:** Fast modern dashboard on `http://127.0.0.1:8001` and floating HUD on `/static/floater.html`.
- **Automated Test Suite:** 5 unit and integration tests passing in `tests/test_stock_scanner.py`.

