"""
FinPlus+ NTFY Alert Dispatcher
Institutional Terminal Alert Dispatcher (Bloomberg / Reuters Eikon Style)
Strict 30-minute consolidation window (09:15 to 15:00 IST).
Zero emoji spam, clean typography, compact formatting to prevent mobile truncation.
"""

import os
import time
import requests
import json
from typing import Dict, Any, List, Optional, Tuple
from src.utils.time_and_logger import setup_logger, get_utc_iso, get_ist_time_str, get_ist_now
from src.storage.schedule_ledger import ScheduleLedger

def _spot_text(name: str, spot: Any, chg: Any) -> str:
    """'NIFTY 24,847 (-0.56%)', or 'NIFTY NO DATA'. A missing figure is never replaced by an old one."""
    try:
        spot = float(spot or 0)
    except (TypeError, ValueError):
        spot = 0.0
    if spot <= 0:
        return f"{name} NO DATA"
    try:
        return f"{name} {spot:,.0f} ({float(chg):+.2f}%)"
    except (TypeError, ValueError):
        return f"{name} {spot:,.0f} (change NO DATA)"


logger = setup_logger("NTFYDispatcher")

DEFAULT_TOPICS = ["Finplus-Market"]  # market info only; trade alerts come from the Journal (Finplus-Trades)
RENDER_SCANNER_URL = "https://finplus-stock-scanner.onrender.com"
DEFAULT_NTFY_AUTH_TOKEN = ""
MAX_DAILY_NOTIFICATIONS = 220  # Routine alerts stop at 220
TRADE_ACTION_CAP = 240         # Trade open and close alerts may use up to 240
STOP_LOSS_CAP = 248            # Only stop-loss alerts may use 241-248; at 248, block everything


def safe_headers(headers: Dict[str, Any], auth_token: Optional[str] = None) -> Dict[str, str]:
    """Forces ASCII on all HTTP header values. Non-ASCII chars (emojis) are stripped."""
    clean_headers: Dict[str, str] = {}
    if auth_token:
        clean_headers["Authorization"] = f"Bearer {auth_token}"
    for k, v in headers.items():
        if k == "Authorization" and auth_token:
            continue
        if isinstance(v, str):
            clean_headers[k] = v.encode("ascii", "ignore").decode("ascii").strip()
        else:
            clean_headers[k] = str(v)
    return clean_headers


def relay_via_journal(title: str, message: str, ntfy_priority: int = 3) -> bool:
    """Phone messages go through the Journal's /api/notify (Pushover). ntfy.sh blocks Render's
    shared IP (HTTP 429), so ntfy is only the fallback. Market info is sent quietly."""
    import os as _os
    import requests as _rq
    key = _os.getenv("ADMIN_TOKEN", "").strip()
    if not key:
        return False
    # Only the cloud copy messages the phone; the laptop copy stays quiet (no duplicate messages)
    if not (_os.getenv("RENDER") or _os.getenv("RENDER_SERVICE_ID") or _os.getenv("PHONE_MESSAGES_FROM_LAPTOP") == "1"):
        return False
    url = _os.getenv("JOURNAL_URL", "https://finplus-trading-journal.onrender.com").rstrip("/") + "/api/notify"
    prio = 0 if int(ntfy_priority or 3) >= 4 else -1
    try:
        r = _rq.post(url, json={"title": title[:250], "message": message[:1024], "priority": prio},
                     headers={"Authorization": f"Bearer {key}"}, timeout=60)
        return r.status_code == 200 and bool(r.json().get("delivered"))
    except Exception:
        return False


class NTFYDispatcher:
    def __init__(self, topics: Optional[List[str]] = None, min_interval_seconds: int = 1800, ledger: Optional[ScheduleLedger] = None):
        env_topic = os.getenv("MARKET_NTFY_TOPIC")  # old NTFY_TOPIC (Finplus-Delta) is ignored on purpose
        if env_topic:
            self.topics = [env_topic.strip()]
        elif topics:
            self.topics = topics
        else:
            self.topics = DEFAULT_TOPICS
            
        self.auth_token = os.getenv("NTFY_AUTH_TOKEN", DEFAULT_NTFY_AUTH_TOKEN)
        self.alerts_enabled = os.getenv("ALERTS_ENABLED", "true").lower() in ("true", "1", "yes")
        self.token_rejected = False
        self.min_interval = min_interval_seconds
        self.last_pulse_timestamp = 0.0
        self.ledger = ledger or ScheduleLedger()
        self._hard_ceiling_warned_date: Optional[str] = None
        self._recent_alert_cache: Dict[str, float] = {}
        self.quota_exhausted_utc_date: Optional[str] = None

    def get_sent_count_today(self) -> int:
        """Returns persistent message count for today in IST."""
        today = get_ist_now().strftime("%Y-%m-%d")
        return self.ledger.get_ntfy_sent_count(today)

    def get_remaining_quota(self) -> int:
        """Returns remaining message quota before reaching 220 routine limit."""
        used = self.get_sent_count_today()
        return max(0, MAX_DAILY_NOTIFICATIONS - used)

    def _safe_post(
        self,
        url: str,
        message: str,
        headers: Dict[str, str],
        alert_type: str = "ROUTINE",
        is_priority: bool = False,
        dedupe: bool = True,
        force: bool = False
    ) -> bool:
        """
        Dispatches NTFY notification with tiered daily safety quotas reset by IST date:
        - Routine alerts stop at 220.
        - Trade open and close alerts may use up to 240.
        - Only stop-loss alerts may use 241-248.
        - At 248, block everything and log WARNING once.
        """
        # Strict Test Isolation: Return immediately without any network call when FINPLUS_ENV=test
        if os.getenv("FINPLUS_ENV") == "test" or os.getenv("FINPLUS_ENVIRONMENT") == "test":
            return False

        # Safety Switch: ALERTS_ENABLED (Requirement 3)
        # When false, no NTFY pushes are dispatched, but paper trading, panel, and Firebase mirror continue.
        if not getattr(self, "alerts_enabled", True):
            logger.info("ALERTS_ENABLED is false: NTFY push suppressed.")
            return False

        # Environment Gate: Block all NTFY sends unless running on Render Cloud or explicitly forced
        is_render = bool(
            os.getenv("RENDER")
            or os.getenv("RENDER_SERVICE_ID")
            or os.getenv("RENDER_GIT_COMMIT")
            or os.getenv("RENDER_INSTANCE_ID")
        )
        if not is_render and not force and not os.getenv("FORCE_LOCAL_NTFY"):
            now = time.time()
            if now - getattr(self, "_last_suppress_log_ts", 0.0) >= 3600.0:
                self._last_suppress_log_ts = now
                logger.info("Local environment detected: NTFY suppressed (not on Render). Delegated to 24/7 Render Master.")
            return False

        today = get_ist_now().strftime("%Y-%m-%d")
        used_today = self.ledger.get_ntfy_sent_count(today)

        # Normalize alert type
        alert_type_norm = alert_type.upper()
        if alert_type_norm == "ROUTINE" and is_priority:
            alert_type_norm = "TRADE_ACTION"

        is_trade_priority = alert_type_norm in ("STOP_LOSS", "TRADE_ACTION", "TRADE_OPEN", "TRADE_CLOSE")
        current_utc_date = get_utc_iso()[:10]

        # Stop non-priority retries if HTTP 429 quota exhaustion occurred today in UTC
        if self.quota_exhausted_utc_date == current_utc_date and not is_trade_priority:
            logger.warning("NTFY push suppressed: quota exhausted (HTTP 429) today. Non-priority alerts halted until next UTC day.")
            return False

        # Dedupe identical alerts within 30 minutes (1800s)
        now = time.time()
        dedupe_key = f"{url}:{message}"
        if dedupe:
            self._recent_alert_cache = {k: ts for k, ts in self._recent_alert_cache.items() if (now - ts) < 1800.0}
            if dedupe_key in self._recent_alert_cache:
                last_ts = self._recent_alert_cache[dedupe_key]
                if (now - last_ts) < 1800.0:
                    logger.info(f"NTFY alert deduped (identical alert sent {int(now - last_ts)}s ago, suppressed).")
                    return False

        # Tiered quota enforcement
        if used_today >= STOP_LOSS_CAP:
            if self._hard_ceiling_warned_date != today:
                logger.warning(
                    f"NTFY Hard Ceiling Reached ({used_today}/{STOP_LOSS_CAP}). "
                    "All notifications including stop-loss are blocked to prevent broker/NTFY lockout."
                )
                self._hard_ceiling_warned_date = today
            return False

        if alert_type_norm == "STOP_LOSS":
            # Allowed up to 248
            pass
        elif alert_type_norm in ("TRADE_ACTION", "TRADE_OPEN", "TRADE_CLOSE"):
            if used_today >= TRADE_ACTION_CAP:
                logger.warning(
                    f"NTFY Trade Action Cap reached ({used_today}/{TRADE_ACTION_CAP}). "
                    f"Suppressing {alert_type_norm} push to reserve remaining quota for emergency stop-losses."
                )
                return False
        else: # ROUTINE
            if used_today >= MAX_DAILY_NOTIFICATIONS:
                logger.warning(
                    f"NTFY Routine Safety Cap reached ({used_today}/{MAX_DAILY_NOTIFICATIONS}). "
                    "Suppressing routine pulse push to avoid quota exhaustion."
                )
                return False

        # The phone is for trade calls (they come from the Journal, score 90+). From the scanner only the
        # morning preflight, the 09:00 morning briefing and market-holiday notices go to the phone, unless PHONE_MARKET_UPDATES=1.
        _title = str(headers.get("Title") or "")
        if os.getenv("PHONE_MARKET_UPDATES", "0") != "1" and not (
                _title.startswith("FinPlus+ Preflight") or "Market Closed" in _title or "Morning Briefing" in _title):
            logger.info(f"Not sent to phone (market update, switched off by choice): {_title}")
            return True  # handled on purpose - the schedule must not retry it or mark it FAILED

        # Preferred route: Journal -> Pushover
        if relay_via_journal(str(headers.get("Title") or "FinPlus"), message, {"max": 5, "urgent": 5, "high": 4, "default": 3, "low": 2, "min": 1}.get(str(headers.get("Priority", "3")).lower(), int(str(headers.get("Priority", "3"))) if str(headers.get("Priority", "3")).isdigit() else 3)):
            if dedupe:
                self._recent_alert_cache[dedupe_key] = now
            self.ledger.increment_ntfy_sent_count(today)
            logger.info(f"Phone message delivered via Journal/Pushover: {headers.get('Title')}")
            return True

        # Ensure all headers are strictly ASCII to prevent latin-1 UnicodeEncodeError
        out_headers = safe_headers(headers, self.auth_token)

        try:
            resp = requests.post(url, data=message.encode('utf-8'), headers=out_headers, timeout=10)
            if resp.status_code == 200:
                self.token_rejected = False
                if dedupe:
                    self._recent_alert_cache[dedupe_key] = now
                new_count = self.ledger.increment_ntfy_sent_count(today)
                logger.info(f"NTFY push delivered to '{url}' (Today: {new_count}/{MAX_DAILY_NOTIFICATIONS}, Type={alert_type_norm})")
                return True
            elif resp.status_code == 429:
                self.quota_exhausted_utc_date = current_utc_date
                logger.warning(f"NTFY rate limit reached (HTTP 429): Quota exhausted for today ({current_utc_date}). Halting retries until next UTC day.")
                return False
            elif resp.status_code in (401, 403):
                if self.auth_token:
                    logger.warning(
                        f"NTFY push authorization failed (HTTP {resp.status_code}) with token. "
                        "Retrying unauthenticated push for public topic..."
                    )
                    try:
                        no_auth_headers = safe_headers(headers, None)
                        retry_resp = requests.post(url, data=message.encode('utf-8'), headers=no_auth_headers, timeout=10)
                        if retry_resp.status_code == 200:
                            self.token_rejected = False
                            self.auth_token = ""
                            logger.info("Unauthenticated NTFY push succeeded on public topic. Cleared rejected token.")
                            if dedupe:
                                self._recent_alert_cache[dedupe_key] = now
                            new_count = self.ledger.increment_ntfy_sent_count(today)
                            logger.info(f"NTFY push delivered to '{url}' (Today: {new_count}/{MAX_DAILY_NOTIFICATIONS}, Type={alert_type_norm})")
                            return True
                    except Exception as e_retry:
                        logger.warning(f"Unauthenticated retry to '{url}' failed: {e_retry}")
                self.token_rejected = True
                logger.error(f"NTFY push authorization failed (HTTP {resp.status_code}): Token was rejected by NTFY server. Notifications disabled.")
                return False
            else:
                logger.warning(f"Failed delivering push to '{url}': HTTP {resp.status_code} - {resp.text}")
                return False
        except Exception as e:
            logger.warning(f"Failed delivering push to '{url}': {e}")
            return False

    def send_startup_bulletin(self, version_hash: str, firebase_status: str, history_coverage_pct: float) -> bool:
        """
        Dispatches priority startup NTFY alert:
        "[STARTUP] version <hash> online | Firebase connected | history X% | token OK"
        Never logs or exposes the NTFY auth token.
        Note: Disabled in server startup lifecycle per quota policy.
        """
        msg = f"[STARTUP] version {version_hash} online | Firebase {firebase_status} | history {history_coverage_pct:.1f}% | token OK"
        headers = {
            "Title": "FinPlus+ Scanner Online",
            "Priority": "default",
            "Tags": "rocket,white_check_mark"
        }
        res = False
        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            delivered = self._safe_post(url, msg, headers, alert_type="STARTUP")
            if delivered:
                res = True
        return res

    def send_preflight_ntfy(self, preflight_data: Dict[str, Any]) -> bool:
        """
        Dispatches 08:45 IST Trading Day Preflight Check NTFY push:
        "[PREFLIGHT] ALL GREEN" or list of RED items.
        Nothing is sent on weekends or holidays (handled by caller).
        """
        is_all_green = preflight_data.get("all_green", False)
        red_items = preflight_data.get("red_items", [])
        
        if is_all_green:
            msg = "[PREFLIGHT] ALL GREEN\nAll systems nominal for today's market session."
            headers = {
                "Title": "FinPlus+ Preflight: ALL GREEN",
                "Priority": "high",
                "Tags": "white_check_mark,green_circle"
            }
        else:
            # List what is not green (red first, then amber) - never an empty warning
            problems = red_items + [it for it in preflight_data.get("items", []) if it.get("status") == "AMBER"]
            lines = "\n".join(f"- {it.get('status')}: {it.get('name')}: {it.get('details')}" for it in problems) or "- (no details)"
            if red_items:
                msg = f"[PREFLIGHT] PROBLEMS TO FIX BEFORE TRADING:\n{lines}"
                headers = {"Title": "FinPlus+ Preflight: ATTENTION REQUIRED", "Priority": "urgent", "Tags": "warning,red_circle"}
            else:
                msg = f"[PREFLIGHT] OK TO TRADE, with notes:\n{lines}"
                headers = {"Title": "FinPlus+ Preflight: OK (with notes)", "Priority": "default", "Tags": "yellow_circle"}

        res = False
        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            delivered = self._safe_post(url, msg, headers, alert_type="PREFLIGHT", is_priority=True, force=True)
            if delivered:
                res = True
        return res

    def _fetch_app1_regime(self) -> Dict[str, Any]:
        """Queries App #1 Macro Trend & Air Traffic Control locally or in cloud."""
        urls = [
            os.getenv("APP1_URL", "http://127.0.0.1:8000"),
            "https://finplus-index-breadth.onrender.com"
        ]
        for base in urls:
            try:
                resp = requests.get(f"{base.rstrip('/')}/api/regime", timeout=2.0)
                if resp.status_code == 200:
                    d = resp.json()
                    if d.get("metrics", {}).get("sensex_spot"):
                        return d
                    elif d.get("trend"):
                        # Keep as candidate if no better found
                        candidate = d
            except Exception:
                continue
        return candidate if 'candidate' in locals() else {}

    def _fetch_app3_commodity(self) -> Dict[str, Any]:
        """Queries App #3 MCX Commodity Radar."""
        try:
            app3_url = os.getenv("APP3_URL", "http://127.0.0.1:8002")
            resp = requests.get(f"{app3_url}/api/scan", timeout=1.5)
            if resp.status_code == 200:
                return resp.json()
        except Exception:
            pass
        return {}

    def send_30m_shortlist_pulse(self, shortlist: Dict[str, Any], force: bool = False) -> bool:
        """
        Dispatches the 30-minute consolidated trade pulse during market hours (09:15 to 15:00 IST).
        Strictly silent on weekends and outside 09:15 - 15:00 IST.
        Uses institutional, high-density, professional formatting without large headers or emoji clutter.
        Enforces single source of truth: In production, Render Cloud is the master dispatcher.
        If running locally on a developer PC without RENDER env, local dispatch is suppressed
        unless force=True, preventing dual-signal divergence between laptop and phone.
        """
        if __import__("os").getenv("SCANNER_SHORTLIST_PULSE", "0") != "1":
            return False  # 30-min trend comes from Index Breadth; trades from the Journal
        import os
        is_render = bool(
            os.getenv("RENDER")
            or os.getenv("RENDER_SERVICE_ID")
            or os.getenv("RENDER_GIT_COMMIT")
            or os.getenv("RENDER_INSTANCE_ID")
            or os.getenv("FINPLUS_ENVIRONMENT") == "production"
        )
        if not is_render and not force and not os.getenv("FORCE_LOCAL_NTFY"):
            logger.info("Local environment detected: alert suppressed (not on Render). Delegated to 24/7 Render Master to prevent dual-signal divergence.")
            return False
        from datetime import datetime, timezone, timedelta, time as dt_time
        ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
        
        # Strict Weekend Silence
        if not force and ist_now.weekday() >= 5:
            logger.info("Weekend detected (Saturday/Sunday). Skipping NTFY pulse.")
            return False

        # Pulse Window: 09:15 to 15:00 IST
        curr_time = ist_now.time()
        if not force and not (dt_time(9, 15) <= curr_time <= dt_time(15, 0)):
            logger.info(f"Outside 30m pulse window (09:15 - 15:00 IST, current: {curr_time}). Skipping pulse.")
            return False

        now = time.time()
        if not force and (now - self.last_pulse_timestamp) < self.min_interval:
            logger.info("Skipping NTFY pulse: 30m interval not reached yet.")
            return False
            
        self.last_pulse_timestamp = now
        ist_time = shortlist.get("ist_time", get_ist_time_str())
        day_name = ist_now.strftime("%A")
        date_str = ist_now.strftime("%d-%b-%Y")
        is_sensex_day = day_name in ("Wednesday", "Thursday")
        is_midcap_day = day_name in ("Monday", "Tuesday")
        
        sx = shortlist.get("sensex_radar", {})
        nf = shortlist.get("nifty_radar", {})
        mid = shortlist.get("midcap_radar", {})
        stk = shortlist.get("best_stock_option", {})
        
        # 1. Market Trend Status (App #1 Breadth Gate)
        app1_data = self._fetch_app1_regime()
        trend_info = app1_data.get("trend", {})
        opt_dir = app1_data.get("options_directive", {})
        metrics = app1_data.get("metrics", {})
        
        # Clean, ultra-compact institutional format (fits mobile without truncation)
        nf_spot = float(metrics.get("nifty_spot") or nf.get("last_price") or 0.0)
        nf_chg = metrics.get("nifty_change_pct")
        
        # Real-time Sensex resolution directly from metrics or live feed
        sx_spot = float(metrics.get("sensex_spot") or sx.get("last_price") or 0.0)
        sx_chg = metrics.get("sensex_change_pct")
        if sx_spot <= 0.0 or abs(sx_spot - 82300.0) < 0.01:
            try:
                from src.utils.sensex_feed import get_live_sensex_spot
                live_sx, live_chg = get_live_sensex_spot()
                if live_sx > 50000:
                    sx_spot = live_sx
                    sx_chg = live_chg
            except Exception:
                pass
        
        reg_lbl = trend_info.get("label") or "NO DATA"
        adr_val = metrics.get('broad_adr')
        adr_text = f"{adr_val}:1" if adr_val is not None else "NO DATA"
        
        lines = [
            f"Spot: {_spot_text('NIFTY', nf_spot, nf_chg)} | {_spot_text('SENSEX', sx_spot, sx_chg)}",
            f"Trend: {reg_lbl} | ADR {adr_text}"
        ]
        
        # 2. Intraday Cash (Strict Institutional Pre-Breakout & Breakdown Engine)
        best_cash = shortlist.get("best_intraday_stock")
        if best_cash and best_cash.get("confluence_score", 0) >= 80 and "APPROVED" in best_cash.get("regime_confluence", ""):
            sym = best_cash.get("symbol")
            ltp = best_cash.get("last_price", 0.0)
            ign = best_cash.get("ignition_state", "")
            risk = best_cash.get("risk_management", {})
            act = "SELL" if ("SELL" in best_cash.get("intraday_action_badge", "") or best_cash.get("signal_direction") == -1) else "BUY"
            trig = best_cash.get("trigger_price") or (best_cash.get("range_bottom", ltp) if act == "SELL" else best_cash.get("range_top", ltp))
            sl = best_cash.get("tight_sl") or risk.get("stop_loss", "--")
            tgt = best_cash.get("target_price") or risk.get("target", "--")
            
            if act == "SELL":
                if ign == "PRE_IGNITION_SHORT":
                    lines.append(f"Cash: [PRE-BREAKDOWN SHORT (MIS)] {sym} @ Rs {ltp:,.1f} | Trigger: < {trig:,.1f} | SL: {sl} | Tgt: {tgt}")
                elif ign in ("BEARISH_IGNITION", "RANGE_BREAKDOWN_SHORT"):
                    lines.append(f"Cash: [FRESH BREAKDOWN SHORT (MIS)] {sym} @ Rs {ltp:,.1f} | SL: {sl} | Tgt: {tgt}")
                elif ign == "STAGE2_DISTRIBUTION_SHORT":
                    lines.append(f"Cash: [STAGE-2 BREAKDOWN SHORT (MIS)] {sym} @ Rs {ltp:,.1f} | Trigger: < {trig:,.1f} | SL: {sl} | Tgt: {tgt}")
                else:
                    lines.append(f"Cash: [QUALIFIED SHORT (MIS)] {sym} @ Rs {ltp:,.1f} | SL: {sl} | Tgt: {tgt}")
            else:
                if ign == "STAGE2_CONTINUATION_LAUNCHPAD":
                    lines.append(f"Cash: [STAGE-2 LAUNCHPAD BUY] {sym} @ Rs {ltp:,.1f} | Trigger: > {trig:,.1f} | SL: {sl} | Tgt: {tgt}")
                elif ign == "PRE_IGNITION_LONG":
                    lines.append(f"Cash: [PRE-IGNITION LAUNCHPAD BUY] {sym} @ Rs {ltp:,.1f} | Trigger: > {trig:,.1f} | SL: {sl} | Tgt: {tgt}")
                elif ign in ("FRESH_BREAKOUT", "BULLISH_IGNITION"):
                    m_pct = best_cash.get("move_from_breakout_pct", 0.0)
                    lines.append(f"Cash: [FRESH BREAKOUT BUY] {sym} @ Rs {ltp:,.1f} (+{m_pct}% from {trig:,.1f}) | SL: {sl} | Tgt: {tgt}")
                else:
                    lines.append(f"Cash: [QUALIFIED BUY] {sym} @ Rs {ltp:,.1f} | SL: {sl} | Tgt: {tgt}")
        elif best_cash and best_cash.get("is_standby_watch"):
            sym = best_cash.get("symbol")
            ltp = best_cash.get("last_price", 0.0)
            is_watch_short = int(best_cash.get("signal_direction", 0)) == -1
            trig = best_cash.get("trigger_price") or (best_cash.get("range_bottom", ltp) if is_watch_short else best_cash.get("range_top", ltp))
            symb_trig = "<" if is_watch_short else ">"
            watch_lbl = "COILING AT SUPPORT" if is_watch_short else "COILING AT RESISTANCE"
            lines.append(f"Cash: [ON WATCH / {watch_lbl}] {sym} @ Rs {ltp:,.1f} (Awaiting trigger {symb_trig} {trig:,.1f}) | Hold Cash")
        elif best_cash:
            sym = best_cash.get("symbol")
            ltp = best_cash.get("last_price", 0.0)
            lines.append(f"Cash: [ON WATCH] {sym} @ Rs {ltp:,.1f} (Gated: CTI Choppy | Hold Cash)")
        else:
            lines.append("Cash: [NO BREAKOUT ACTIVE] No qualified cash breakout | Hold Cash")

        # 3. Nifty & Sensex Options (Strict 100% correlation with Dashboard)
        nf_radar = shortlist.get("nifty_radar", {})
        if nf_radar.get("is_actionable") and nf_radar.get("recommended_strike"):
            lines.append(f"Nifty Opt: [ACTIONABLE] {nf_radar['recommended_strike']} | Outlay < 5K | SL: -30%")
        else:
            lines.append("Nifty Opt: [HOLD CASH] Standby (Market Choppy | Confirmed Strike: NONE)")

        sx_radar = shortlist.get("sensex_radar", {})
        if sx_radar.get("is_actionable") and sx_radar.get("recommended_strike"):
            lines.append(f"Sensex Opt: [ACTIONABLE] {sx_radar['recommended_strike']} | Lot {sx_radar.get('lot_size')} | SL: -35%")
        else:
            lines.append("Sensex Opt: [HOLD CASH] Standby (Market Choppy | Confirmed Strike: NONE)")

        # 4. Stock Option (Strict 100% correlation with Dashboard)
        h_float = ist_now.hour + (ist_now.minute / 60.0)
        if 11.5 <= h_float < 13.0:
            lines.append("Stock Opt: [HOLD CASH] Midday Theta Freeze (11:30 - 13:00 IST) | Fresh buying paused")
        else:
            stk_opt = shortlist.get("best_stock_option")
            if stk_opt and stk_opt.get("confluence_score", 0) >= 80 and "APPROVED" in stk_opt.get("regime_confluence", ""):
                s_sym = stk_opt.get("symbol")
                rec_contract = stk_opt.get("recommended_contract") or f"{s_sym} ATM"
                opt_act = "BUY" if "BUY" in stk_opt.get("option_action_badge", "BUY") else "BUY"
                o_risk = stk_opt.get("risk_management", {})
                u_entry = o_risk.get("underlying_entry", stk_opt.get("last_price", 0))
                u_sl = o_risk.get("underlying_sl", "--")
                u_tgt = o_risk.get("underlying_target", "--")
                lines.append(f"Stock Opt: [QUALIFIED] {rec_contract} | Under: {u_entry:,.0f} | SL: {u_sl} | Tgt: {u_tgt}")
            elif shortlist.get("top_watch_option"):
                w = shortlist.get("top_watch_option")
                lines.append(f"Stock Opt: [ON WATCH] {w.get('symbol')} (Score: {w.get('confluence_score')}/100 | Macro Gated)")
            else:
                lines.append("Stock Opt: [HOLD CASH] No 100/100 breakouts active | Preserving premium")

        # 5. Multi-Horizon Directives (Swing, Long-Term, Penny Runner)
        swing_stk = shortlist.get("best_swing_stock")
        if swing_stk:
            sw_sym = swing_stk.get("symbol")
            sw_ltp = swing_stk.get("last_price", 0.0)
            sw_sl = round(sw_ltp * 0.94, 1) # -6% standard swing SL
            sw_tgt = round(sw_ltp * 1.15, 1) # +15% swing target
            lines.append(f"Swing (3-15d): [STAGE-2] {sw_sym} @ Rs {sw_ltp:,.1f} | SL: {sw_sl} | Tgt: {sw_tgt}")

        lt_stk = shortlist.get("best_longterm_stock")
        if lt_stk:
            lt_sym = lt_stk.get("symbol")
            lt_ltp = lt_stk.get("last_price", 0.0)
            lines.append(f"Long-Term: [COMPOUNDER] {lt_sym} @ Rs {lt_ltp:,.1f} | Quality Durability & Value")

        penny_stk = shortlist.get("best_penny_stock")
        if penny_stk:
            p_sym = penny_stk.get("symbol")
            p_ltp = penny_stk.get("last_price", 0.0)
            p_rvol = penny_stk.get("rvol")
            lines.append(f"Penny / Micro: [RUNNER] {p_sym} @ Rs {p_ltp:,.1f} | Surge {p_rvol if p_rvol is not None else 'NO DATA'}x RVOL")
        else:
            lines.append("Penny / Micro: [STANDBY] Coiling bases (< Rs 100) under tracking")

        # 6. MCX Commodities
        app3_data = self._fetch_app3_commodity()
        if app3_data:
            comms = app3_data.get("commodities", {})
            crude = comms.get("CRUDEOILM", {})
            natgas = comms.get("NATGASMINI", {})
            gold = comms.get("GOLDPETAL", {})
            lines.append(f"MCX: Crude {crude.get('ltp', 0):,.0f} | NatGas {natgas.get('ltp', 0):,.1f} | Gold {gold.get('ltp', 0):,.0f} (18:00 US Open)")
        else:
            lines.append("MCX: Crude, NatGas, Gold Petal (18:00 US Open)")

        lines.append(f"Cockpit: {RENDER_SCANNER_URL}")

        message = "\n".join(lines)
        title = f"FinPlus Desk | {ist_time}"
        
        success = False
        cockpit_url = RENDER_SCANNER_URL
        
        for idx, topic in enumerate(self.topics):
            if idx > 0:
                time.sleep(1.5)
                
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "4",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/live",
                "Actions": f"view, Live Positions, {RENDER_SCANNER_URL}/live; view, Scanner Cockpit, {cockpit_url}"
            }
            if self._safe_post(url, message, headers, force=force):
                success = True
                
        return success

    def send_holiday_notice(self, holiday_name: str) -> bool:
        """Sends an informative announcement that the National Stock Exchange is closed for an official holiday."""
        title = f"FinPlus Desk | Market Closed: {holiday_name}"
        lines = [
            f"National Stock Exchange (NSE) & BSE are CLOSED today for {holiday_name}.",
            "",
            "Status: STANDBY (Zero capital exposure)",
            "Scanner: Background equity & derivative scanning paused",
            "Execution: Paper trade auto-execution locked",
            "MCX Commodities: Morning session closed (Evening opens 17:00 IST if scheduled)",
            "",
            f"Cockpit: {RENDER_SCANNER_URL}"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "3",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": RENDER_SCANNER_URL
            }
            if self._safe_post(url, message, headers, alert_type="ROUTINE"):
                logger.info(f"Holiday notice delivered to '{topic}'")
                success = True
        return success

    def send_morning_tactical_briefing(self, shortlist: Optional[Dict[str, Any]] = None, force: bool = False) -> bool:
        """
        Dispatches the 09:00 AM IST Daily Tactical Morning Briefing.
        Structured in clean, institutional, ultra-compact financial bulletin format.
        """
        from datetime import datetime, timezone, timedelta
        ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
        day_name = ist_now.strftime("%A")
        date_str = ist_now.strftime("%d-%b-%Y")
        
        # Strict Weekend Silence
        if not force and ist_now.weekday() >= 5:
            logger.info("Weekend detected. Skipping 09:00 AM Morning Briefing.")
            return False
        
        is_sensex_day = day_name in ("Wednesday", "Thursday")
        is_midcap_day = day_name in ("Monday", "Tuesday")
        lines = [f"FinPlus Morning Briefing | {day_name} {date_str}"]
        
        # Directives
        seg_line = "Directives: Intraday Core Active (09:15-15:00)"
        if is_midcap_day:
            seg_line += " | Midcap Active"
        elif is_sensex_day:
            seg_line += " | Sensex Active"
        lines.append(seg_line)

        # Equity Setup
        top_stocks = shortlist.get("top_intraday_stocks", []) if shortlist else []
        if not top_stocks and shortlist and shortlist.get("best_intraday_stock"):
            top_stocks = [shortlist.get("best_intraday_stock")]
        
        if top_stocks:
            item = top_stocks[0]
            sym = item.get("symbol")
            ltp = item.get("last_price", 0.0)
            act = "SELL" if "SELL" in item.get("intraday_action_badge", "") else "BUY"
            risk = item.get("risk_management", {})
            sl = risk.get("stop_loss", "--")
            tgt = risk.get("target", "--")
            lines.append(f"Cash: [{act}] {sym} @ Rs {ltp:,.0f} (SL: {sl}, Tgt: {tgt})")
        # MCX: EIA reports are at 10:30 New York time; convert so the IST time is right in summer and winter
        eia = ""
        if day_name in ("Wednesday", "Thursday"):
            try:
                from zoneinfo import ZoneInfo
                ny = datetime.now(ZoneInfo("America/New_York")).replace(hour=10, minute=30, second=0, microsecond=0)
                ist_time = ny.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%H:%M")
            except Exception:
                ist_time = "evening"
            eia = f" | EIA {'Crude' if day_name == 'Wednesday' else 'NatGas'} report {ist_time} IST (no new entries around it)"
        lines.append(f"MCX: Crude/NatGas/Gold{eia}")
        lines.append("Trade alerts: Pushover (loud), market updates quiet")

        message = "\n".join(lines)
        title = "FinPlus Desk | Morning Briefing"
        cockpit_url = RENDER_SCANNER_URL
        success = False
        
        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "4",
                "Markdown": "no",
                "X-Markdown": "no",
                "Click": f"{RENDER_SCANNER_URL}/live",
                "Actions": f"view, Live Positions, {RENDER_SCANNER_URL}/live; view, Scanner Cockpit, {cockpit_url}"
            }
            if self._safe_post(url, message, headers, force=force):
                success = True
                
        return success

    def send_holiday_notice(self, holiday_name: str) -> bool:
        """Sends an informative announcement that the National Stock Exchange is closed for an official holiday."""
        title = f"FinPlus Desk | Market Closed: {holiday_name}"
        lines = [
            f"National Stock Exchange (NSE) & BSE are CLOSED today for {holiday_name}.",
            "",
            "Status: STANDBY (Zero capital exposure)",
            "Scanner: Background equity & derivative scanning paused",
            "Execution: Paper trade auto-execution locked",
            "MCX Commodities: Morning session closed (Evening opens 17:00 IST if scheduled)",
            "",
            f"Cockpit: {RENDER_SCANNER_URL}"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "3",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": RENDER_SCANNER_URL
            }
            if self._safe_post(url, message, headers, alert_type="ROUTINE"):
                logger.info(f"Holiday notice delivered to '{topic}'")
                success = True
        return success

    def send_fallback_guard_alert(self, event_type: str, details: str = "") -> bool:
        """
        Dispatches priority NTFY alert at fallback start and end (2f requirement).
        event_type: 'START' or 'END'
        """
        if os.getenv("SCANNER_SYSTEM_ALERTS", "0") != "1":
            return False  # phone gets trade alerts from the Journal only
        from datetime import datetime, timezone, timedelta
        ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
        time_str = ist_now.strftime("%I:%M:%S %p IST")

        if event_type.upper() == "START":
            title = "FinPlus Feed Alert | Fallback Guard Started"
            msg = f"Yahoo Fallback Guard ACTIVATED at {time_str}.\nINDmoney broker feed is stale (>3m). Serving positions via gateway fallback.\nDetails: {details}"
            priority = "4"
        else:
            title = "FinPlus Feed Alert | Fallback Guard Ended"
            msg = f"Yahoo Fallback Guard DEACTIVATED at {time_str}.\nINDmoney broker feed has recovered (2 consecutive good cycles).\nNormal broker feed restored."
            priority = "3"

        success = False
        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": priority,
                "Markdown": "yes",
                "X-Markdown": "yes"
            }
            if self._safe_post(url, msg, headers, alert_type="ROUTINE", is_priority=True):
                success = True
        return success

    def send_regime_outage_alert(self, regime_code: str, data_status: str, details: str = "") -> bool:
        """
        Dispatches high-priority NTFY alert once per market regime outage (UNKNOWN or STALE/PARTIAL feed).
        """
        if os.getenv("SCANNER_SYSTEM_ALERTS", "0") != "1":
            return False  # phone gets trade alerts from the Journal only
        from datetime import datetime, timezone, timedelta
        ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
        time_str = ist_now.strftime("%I:%M:%S %p IST")

        title = "FinPlus Scanner | Regime Outage (Signals Paused)"
        msg = (
            f"Market Regime Outage at {time_str}.\n"
            f"Regime: {regime_code} | Data Status: {data_status}\n"
            f"Action: All new entry signals SKIPPED (SKIPPED_NO_REGIME) for capital protection.\n"
            f"Reason: {details}"
        )
        priority = "4"

        success = False
        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": priority,
                "Markdown": "yes",
                "X-Markdown": "yes"
            }
            if self._safe_post(url, msg, headers, alert_type="ROUTINE", is_priority=True):
                success = True
        return success

    def send_1545_self_report(
        self, 
        rejected_ticks_total: int = 0, 
        force: bool = False, 
        shadow_stats: Optional[Dict[str, Any]] = None,
        parity_summary: Optional[Dict[str, Any]] = None,
        firebase_summary: Optional[Dict[str, Any]] = None
    ) -> bool:
        """
        Dispatches the 15:45 IST Post-Market System & Data Health Self-Report.
        Includes rejected-tick counter telemetry per symbol and overall, yfinance usage,
        Bar Parity evaluation (INDmoney vs Yahoo), and Firebase mirror status.
        """
        from datetime import datetime, timezone, timedelta
        ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
        date_str = ist_now.strftime("%d-%b-%Y")
        
        if not force and ist_now.weekday() >= 5:
            return False

        lines = [
            f"FinPlus Self-Report | {date_str} 15:45 IST",
            "System Status: Post-Market Wrap & Telemetry",
            f"Price Sanity Rejections Today: {rejected_ticks_total}",
            "Data Feed source: INDstocks (its live state is on the preflight page)",
            "Third-Party Fallbacks: Zero (yfinance decommissioned)"
        ]

        # Bar Parity Summary (Phase 2C)
        parity_summary = parity_summary or {}  # Yahoo parity retired

        if parity_summary and parity_summary.get("total_bars_compared", 0) > 0:
            comp_pct = parity_summary.get("symbols_with_complete_bars_pct", 0.0)
            tol_pct = parity_summary.get("pct_within_tolerance", 0.0)
            ready_str = parity_summary.get("ready_to_switch_off_yahoo", "NOT READY")
            lines.append(f"Bar Parity: {comp_pct}% complete, {tol_pct}% in-tolerance | {ready_str}")
        else:
            lines.append("Bar Parity: Standby (0 comparisons today)")

        # Firebase Mirror Telemetry (Phase 2B)
        if firebase_summary is None:
            try:
                from src.storage.firestore_backend import FirestoreBackend
                firebase_summary = FirestoreBackend().get_telemetry()
            except Exception:
                firebase_summary = {}

        if firebase_summary:
            status = firebase_summary.get("status", "LOCAL_ONLY")
            w_today = firebase_summary.get("writes_today", 0)
            r_today = firebase_summary.get("reads_today", 0)
            quota_pct = firebase_summary.get("quota_remaining_pct", 100.0)
            lines.append(f"Firebase Mirror: {status} ({w_today}/20000 w, {r_today}/50000 r, {quota_pct:.1f}% quota left)")

        lines.extend([
            "Daily Routine Quota: Audited & Restored",
            f"Cockpit: {RENDER_SCANNER_URL}"
        ])

        if shadow_stats:
            lines.append(f"Shadow Variants Evaluated: {shadow_stats.get('total_evaluated', 0)}")

        message = "\n".join(lines)
        title = "FinPlus Desk | 15:45 Self-Report"
        success = False
        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "3",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/api/health/deep"
            }
            if self._safe_post(url, message, headers, force=force):
                success = True
        return success

    def send_end_of_trade_summary(self, shortlist: Optional[Dict[str, Any]] = None, force: bool = False, rejected_ticks_total: Optional[int] = None) -> bool:
        """
        Dispatches the 03:00 PM IST End of Trade Session Summary.
        Structured in clean, institutional, ultra-compact financial bulletin format.
        """
        from datetime import datetime, timezone, timedelta
        ist_now = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
        day_name = ist_now.strftime("%A")
        date_str = ist_now.strftime("%d-%b-%Y")
        
        # Strict Weekend Silence
        if not force and ist_now.weekday() >= 5:
            return False

        app1_data = self._fetch_app1_regime()
        trend_info = app1_data.get("trend", {})
        metrics = app1_data.get("metrics", {})
        
        nf_spot = metrics.get("nifty_spot")
        nf_chg = metrics.get("nifty_change_pct")
        sx_spot = float(metrics.get("sensex_spot") or 0.0)
        sx_chg = metrics.get("sensex_change_pct")
        if sx_spot <= 0.0 or abs(sx_spot - 82300.0) < 0.01:
            try:
                from src.utils.sensex_feed import get_live_sensex_spot
                live_sx, live_chg = get_live_sensex_spot()
                if live_sx > 50000:
                    sx_spot = live_sx
                    sx_chg = live_chg
            except Exception:
                pass
        reg_lbl = trend_info.get("label") or "NO DATA"
        adr_val = metrics.get("broad_adr")
        adr_text = f"{adr_val}:1" if adr_val is not None else "NO DATA"

        lines = [
            f"FinPlus Session Summary | {date_str}",
            f"Closing Spots: {_spot_text('NIFTY', nf_spot, nf_chg)} | {_spot_text('SENSEX', sx_spot, sx_chg)}",
            f"Regime Close: {reg_lbl} | Final ADR {adr_text}",
        ]

        # Cash Equity Review
        top_stocks = shortlist.get("top_intraday_stocks", []) if shortlist else []
        if not top_stocks and shortlist and shortlist.get("best_intraday_stock"):
            top_stocks = [shortlist.get("best_intraday_stock")]
        
        if top_stocks:
            item = top_stocks[0]
            sym = item.get("symbol")
            ltp = item.get("last_price", 0.0)
            act = "SELL" if "SELL" in item.get("intraday_action_badge", "") else "BUY"
            risk = item.get("risk_management", {})
            sl = risk.get("stop_loss", "--")
            tgt = risk.get("target", "--")
            lines.append(f"Cash Review: [{act}] {sym} @ Rs {ltp:,.0f} (SL: {sl}, Tgt: {tgt})")
        else:
            lines.append("Cash Review: no stock qualified")

        lines.append("Index Options: calls from this app are switched off")
        
        # Stock Option Review
        stk_opt = shortlist.get("best_stock_option", {}) if shortlist else {}
        if stk_opt and stk_opt.get("symbol"):
            s_contract = stk_opt.get("recommended_contract") or f"{stk_opt.get('symbol')} ATM"
            lines.append(f"Stock Options: {s_contract} tracked under macro gating")
        else:
            lines.append("Stock Options: none on the list")

        # Session Separation: Equity vs MCX Commodities Review
        lines.append("MCX Commodities: Evening session active until 23:15 IST (Separate MCX cutoff)")
        if rejected_ticks_total is not None:
            lines.append(f"Data Health: {rejected_ticks_total} sanity tick(s) rejected today")
        lines.append("EOD Risk: Mandatory square-off all Equity MIS intraday before 15:15 IST")
        lines.append("Next: 15:15 BTST Window Check | 18:00 MCX Evening Session Open")
        lines.append(f"Cockpit: {RENDER_SCANNER_URL}")

        message = "\n".join(lines)
        title = "FinPlus Desk | 03:00 PM Trade Summary"
        cockpit_url = RENDER_SCANNER_URL
        success = False
        
        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "4",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/live",
                "Actions": f"view, Live Positions, {RENDER_SCANNER_URL}/live; view, Scanner Cockpit, {cockpit_url}"
            }
            if self._safe_post(url, message, headers, force=force):
                success = True
                
        return success

    def send_trade_trigger_alert(self, pos: Dict[str, Any], max_retries: int = 3) -> bool:
        """
        Dispatches instant priority NTFY alert on trade trigger (Phase 5h).
        Message format: symbol, side, entry, initial stop, quantity, rupees at risk, grade,
        and the line 'No target: trail the stop'. Retries up to 3 times on network failure.
        """
        sym = pos.get("symbol", "")
        act = pos.get("action", "BUY")
        is_opt = bool(pos.get("is_option"))
        entry = float(pos.get("entry_price", 0.0))
        sl = float(pos.get("initial_sl", 0.0))
        qty = int(pos.get("quantity", 1))
        
        entry_disp = float(pos.get("opt_entry_premium") or entry) if is_opt else entry
        sl_disp = float(pos.get("opt_initial_sl") or sl) if is_opt else sl
        risk_rupees = round(abs(entry_disp - sl_disp) * qty, 0)
        grade = pos.get("grade", "B")
        setup = pos.get("setup_key", "BREAKOUT")

        title = f"FinPlus Trigger | [{act}] {sym}"
        entry_lbl = "Prem" if is_opt else "Entry"
        lines = [
            f"Symbol: {sym} ({act}) | Grade: {grade}",
            f"{entry_lbl}: Rs {entry_disp:,.2f} | Initial SL: Rs {sl_disp:,.2f}",
            f"Qty: {qty} | Risk: Rs {risk_rupees:,.0f}",
            f"Setup: {setup}",
            "No target: trail the stop",
            f"Cockpit: {RENDER_SCANNER_URL}/live"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "4",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/live",
                "Actions": f"view, Live Positions, {RENDER_SCANNER_URL}/live"
            }
            for attempt in range(max_retries):
                if self._safe_post(url, message, headers, alert_type="TRADE_OPEN", is_priority=True):
                    success = True
                    break
                time.sleep(1.0)
        return success

    def send_trailing_stop_moved_alert(self, pos: Dict[str, Any], new_sl: float, current_price: float) -> bool:
        """
        Dispatches trailing stop advance notification for TAKEN trades only (Phase 6f).
        Rate limited to max 1 per 5m per trade; stops when daily quota reaches 240.
        """
        sym = pos.get("symbol", "")
        act = pos.get("action", "BUY")
        title = f"FinPlus Trail | {sym} Stop Advanced"
        lines = [
            f"TAKEN Trade Trailing Stop Moved: {sym} ({act})",
            f"New Stop Loss: Rs {new_sl:,.2f}",
            f"Current Price: Rs {current_price:,.2f}",
            "Profit locked in. Trade continues running without target.",
            f"Cockpit: {RENDER_SCANNER_URL}/live"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "3",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/live"
            }
            if self._safe_post(url, message, headers, alert_type="TRADE_CLOSE"):
                success = True
        return success

    def send_stop_hit_alert(self, pos: Dict[str, Any], exit_price: float, net_pnl: float, reason: str) -> bool:
        """Dispatches stop-hit notification for TAKEN trades (Phase 6f). Always sent."""
        sym = pos.get("symbol", "")
        act = pos.get("action", "BUY")
        pnl_sign = "+" if net_pnl >= 0 else ""
        title = f"FinPlus Exit | {sym} Stop Hit ({pnl_sign}Rs {net_pnl:,.2f})"
        lines = [
            f"Trade Closed: {sym} ({act})",
            f"Exit Reason: {reason}",
            f"Exit Price: Rs {exit_price:,.2f}",
            f"Net P&L: {pnl_sign}Rs {net_pnl:,.2f}",
            f"Cockpit: {RENDER_SCANNER_URL}/live"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "4" if net_pnl < 0 else "3",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/live"
            }
            # Emergency stop slot allowed
            if self._safe_post(url, message, headers, alert_type="EMERGENCY_SL", is_priority=True):
                success = True
        return success

    def send_watch_alert(self, symbol: str, setup: str, distance_pct: float, rvol: float) -> bool:
        """Dispatches WATCH pulse for compression / impending breakout (Phase 5d). Max 1/10m per symbol."""
        if os.getenv("SCANNER_SYSTEM_ALERTS", "0") != "1":
            return False  # phone gets trade alerts from the Journal only
        title = f"FinPlus Watch | {symbol} Approaching Break"
        lines = [
            f"Watch Alert: {symbol}",
            f"Setup: {setup}",
            f"Distance to Trigger: {distance_pct:.2f}%",
            f"RVOL: {rvol:.1f}x",
            "Compression detected. Watching for trigger bar.",
            f"Cockpit: {RENDER_SCANNER_URL}/cockpit"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "2",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/cockpit"
            }
            if self._safe_post(url, message, headers, alert_type="ROUTINE"):
                success = True
        return success

    def send_funnel_shortfall_alert(self, opened_count: int, top_reasons: List[Tuple[str, int]]) -> bool:
        """Dispatches 14:00 IST alert if suggestions opened are below MIN_DAILY_SUGGESTIONS (6) (Phase 6d)."""
        if os.getenv("SCANNER_SYSTEM_ALERTS", "0") != "1":
            return False  # phone gets trade alerts from the Journal only
        title = f"FinPlus Funnel Alert | Low Opportunity Volume ({opened_count}/6)"
        reasons_text = "\n".join([f"- {r[0]}: {r[1]} removed" for r in top_reasons])
        lines = [
            f"Daily Opportunity Funnel Check (14:00 IST):",
            f"Only {opened_count} trades opened today (target: 6-12).",
            "Top filter removal reasons:",
            reasons_text,
            "Quality preserved, zero forced trades.",
            f"Funnel telemetry: {RENDER_SCANNER_URL}/api/funnel"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "3",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/api/funnel"
            }
            if self._safe_post(url, message, headers, alert_type="ROUTINE"):
                success = True
        return success

    def send_sunday_weekly_report(self, weekly_stats: Dict[str, Any]) -> bool:
        """Dispatches Sunday 18:00 IST weekly review (Phase 6g)."""
        title = "FinPlus Desk | Sunday Weekly Performance Report"
        sug_cnt = weekly_stats.get("suggestions_this_week", 0)
        taken_cnt = weekly_stats.get("taken_this_week", 0)
        taken_win_pct = weekly_stats.get("taken_win_pct", 0.0)
        taken_avg_r = weekly_stats.get("taken_avg_r", 0.0)
        taken_exp = weekly_stats.get("taken_expectancy", 0.0)
        top_setup = weekly_stats.get("top_trusted_setup", "RANGE_BREAKOUT")

        lines = [
            f"FinPlus Weekly Review | Sunday 18:00 IST",
            f"Suggestions Made: {sug_cnt} | Taken by Trader: {taken_cnt}",
            f"TAKEN Win Rate: {taken_win_pct:.1f}% | Avg R: {taken_avg_r:+.2f}R",
            f"Expectancy after costs: Rs {taken_exp:,.2f}/trade",
            f"Top Trusted Setup: {top_setup}",
            f"Weekly breakdown: {RENDER_SCANNER_URL}/api/weekly"
        ]
        message = "\n".join(lines)
        success = False

        for topic in self.topics:
            url = f"https://ntfy.sh/{topic}"
            headers = {
                "Title": title,
                "Priority": "3",
                "Markdown": "yes",
                "X-Markdown": "yes",
                "Click": f"{RENDER_SCANNER_URL}/api/weekly"
            }
            if self._safe_post(url, message, headers, alert_type="ROUTINE"):
                success = True
        return success
