"""
FinPlus BTST Options - buy an OTM stock option near the close, hold overnight (at most 7 days).

Research per stock (a handful of liquid F&O stocks, so every stock gets a deep look):
  1. Technicals      daily trend (EMA20/50), RSI14, close vs previous day high/low, where today closed in its
                     range, last-hour momentum on 15m bars
  2. Futures OI      long build-up / short build-up / short covering / long unwinding, scored by the size of the
                     OI change (NSE stock futures, all expiries added up)
  3. Option chain    PCR, today's OI change in calls vs puts (writing), call/put OI walls near the price, IV
  4. Market breadth  regime from the FinPlus breadth app (strong up ... strong down)
  5. Sector heatmap  today's move of the stock's sector index (NSE all-indices)
  6. News            last 48 h headlines (Google News) scored for positive / negative words
  7. Risk flags      India VIX, very high IV, results / board meeting inside the holding window
Direction = sign of the total; confidence (0-100) = its size, cut by the risk flags.

Strike: the nearest out-of-the-money strike whose one-lot cost is within Rs 3,000 (also shows the nearest
within Rs 2,000), on the nearest monthly expiry. No calls in the last 3 days before expiry, and open trades
exit by then (no physical settlement); expiries under 10 days away are labelled. Stop 50 % of premium, target +100 %, max 7 days. One lot.
"""
from __future__ import annotations

import datetime
import logging
import math
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from src.btst import oi_history, results_dates

logger = logging.getLogger("btst")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# Liquid F&O stocks, lot <= 500 (Reliance allowed at 500). Sector index used for the heatmap.
UNIVERSE: Dict[str, str] = {
    "RELIANCE": "NIFTY OIL & GAS", "TCS": "NIFTY IT", "BAJAJ-AUTO": "NIFTY AUTO",
    "INFY": "NIFTY IT", "HCLTECH": "NIFTY IT", "COFORGE": "NIFTY IT", "PERSISTENT": "NIFTY IT",
    "LT": "NIFTY INFRASTRUCTURE", "M&M": "NIFTY AUTO", "TVSMOTOR": "NIFTY AUTO", "EICHERMOT": "NIFTY AUTO",
    "HEROMOTOCO": "NIFTY AUTO", "MARUTI": "NIFTY AUTO", "BHARTIARTL": "NIFTY MEDIA", "TITAN": "NIFTY CONSUMER DURABLES",
    "DIXON": "NIFTY CONSUMER DURABLES", "TRENT": "NIFTY CONSUMPTION", "HAL": "NIFTY INDIA DEFENCE",
    "SIEMENS": "NIFTY INFRASTRUCTURE", "ABB": "NIFTY INFRASTRUCTURE", "POLYCAB": "NIFTY CONSUMER DURABLES",
    "INDIGO": "NIFTY SERVICES SECTOR", "SUNPHARMA": "NIFTY PHARMA", "CIPLA": "NIFTY PHARMA",
    "DIVISLAB": "NIFTY PHARMA", "ASIANPAINT": "NIFTY CONSUMPTION", "HINDUNILVR": "NIFTY FMCG",
    "BAJAJFINSV": "NIFTY FINANCIAL SERVICES", "MUTHOOTFIN": "NIFTY FINANCIAL SERVICES", "MCX": "NIFTY CAPITAL MARKETS",
    "BSE": "NIFTY CAPITAL MARKETS", "ADANIENT": "NIFTY METAL", "ADANIPORTS": "NIFTY INFRASTRUCTURE",
}
BHARTIARTL_FIX = {"BHARTIARTL": "NIFTY 50"}  # no telecom index on NSE; use the market itself
UNIVERSE.update(BHARTIARTL_FIX)
# Index options (cash-settled - no physical delivery). Heatmap uses the broad midcap index.
INDEX_SYMBOLS = {"MIDCPNIFTY"}
UNIVERSE["MIDCPNIFTY"] = "NIFTY MIDCAP 100"
MAX_LOT = 500
BUDGET = 2000.0
STRETCH_BUDGET = 3000.0
SHORT_EXPIRY_DAYS = 10   # below this a suggestion is labelled: it cannot be held the full 7 days
NO_CALL_DAYS = 3         # no calls at all in the last 3 days before expiry; open trades exit then too
NSE = "https://www.nseindia.in"      # NSE moved its site and data here from nseindia.com in late 2026
NSE_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                             "Chrome/120.0.0.0 Safari/537.36", "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
INDSTOCKS = "https://api.indstocks.com"
# INDstocks' names for sector indices that NSE's own list spells differently (compared without spaces and signs)
INDEX_ALIASES = {"NIFTY INFRASTRUCTURE": ("NIFTY INFRA",), "NIFTY FINANCIAL SERVICES": ("NIFTY FIN SERVICE", "FINNIFTY"),
                 "NIFTY SERVICES SECTOR": ("NIFTY SERV SECTOR",), "NIFTY CONSUMER DURABLES": ("NIFTY CONSR DURBL",),
                 "NIFTY CONSUMPTION": ("NIFTY INDIA CONSUMPTION",), "NIFTY INDIA DEFENCE": ("NIFTY IND DEFENCE",),
                 "NIFTY OIL & GAS": ("NIFTY OIL AND GAS",), "NIFTY CAPITAL MARKETS": ("NIFTY CAPITAL MKT",),
                 "NIFTY MIDCAP 100": ("NIFTY MIDCAP100",)}
VIX_CODE = "NIDX_40000107"
BREADTH_URL = os.getenv("APP1_URL", "https://finplus-index-breadth.onrender.com").rstrip("/")

POS_WORDS = ("surge", "jump", "rally", "gain", "rise", "rises", "soar", "record high", "upgrade", "buy rating", "beats",
             "profit up", "order win", "wins order", "bags", "approval", "strong", "outperform", "raises", "hike target",
             "expansion", "acquire", "bullish", "top gainer", "52-week high", "dividend", "bonus", "buyback")
NEG_WORDS = ("fall", "falls", "drop", "slump", "plunge", "crash", "tumble", "downgrade", "sell rating", "miss", "loss",
             "profit down", "weak", "probe", "raid", "penalty", "fine", "lawsuit", "ban", "resign", "fraud", "default",
             "cut target", "bearish", "top loser", "52-week low", "pledge", "block deal", "stake sale", "warning")


# ----------------------------------------------------------------------------------------------- data access
class NSEClient:
    def __init__(self) -> None:
        self.s = requests.Session()
        self._cookie_at = 0.0
        self._lock = threading.Lock()
        self.errors: Dict[str, str] = {}     # {path: why the last call failed}, shown in the page's diag

    def get(self, path: str, timeout: float = 10.0) -> Optional[Any]:
        name = path.split("?")[0]
        with self._lock:
            if time.time() - self._cookie_at > 300:
                try:
                    self.s.get(NSE, headers=NSE_HEADERS, timeout=8)
                    self.s.get(NSE + "/option-chain", headers=NSE_HEADERS, timeout=8)
                    self._cookie_at = time.time()
                except requests.RequestException:
                    pass
        for attempt in (1, 2):
            try:
                r = self.s.get(NSE + path, headers=NSE_HEADERS, timeout=timeout)
                if r.status_code == 200:
                    out = r.json()
                    self.errors.pop(name, None)
                    return out
                self.errors[name] = f"HTTP {r.status_code}"
                if r.status_code in (401, 403) and attempt == 1:
                    self._cookie_at = 0
                    self.s.get(NSE, headers=NSE_HEADERS, timeout=8)
                    continue
                logger.info("NSE %s -> HTTP %s", path, r.status_code)
            except (requests.RequestException, ValueError) as exc:
                self.errors[name] = type(exc).__name__
                logger.info("NSE %s failed: %s", path, type(exc).__name__)
            time.sleep(0.5)
        return None


# Volume filter: off since 16-Dec-2026 (owner's decision). BTST_MIN_REL_VOL=1.3 switches it back on; note that at the
# 10:30 run it compares the partial day's volume with full-day averages.
MIN_REL_VOL = float(os.getenv("BTST_MIN_REL_VOL", "0"))

# Choppy-market filter: no call is validated while the Market Breadth app reports the session's market trend as
# CHOPPY or CHOPPY_DIVERGENT. Nothing else counts as choppy. BTST_BLOCK_CHOPPY=0 switches the filter off.
BLOCK_CHOPPY = os.getenv("BTST_BLOCK_CHOPPY", "1") != "0"

# INDstocks' futures OI earns points except in the last days before a monthly expiry. While positions roll into the next
# month its live total counts both months until NSE nets them in the evening: on 24-Dec-2026 (expiry 29-Dec) every stock was
# up 10 to 37 % while NSE's own record had 32 of 33 within 5 %. On 30-Dec, after the expiry, it agreed with Dhan's figures.
# The window is BTST_ROLLOVER_DAYS calendar days up to and including the expiry day (7 is a judgement: 24-Dec was 5 before).
# BTST_SCORE_BROKER_FUTURES=1 always scores it, 0 never does.
SCORE_BROKER_FUTURES = {"1": True, "0": False}.get(os.getenv("BTST_SCORE_BROKER_FUTURES", "").strip())
ROLLOVER_DAYS = int(os.getenv("BTST_ROLLOVER_DAYS", "7"))


def broker_futures_usable(fut: Dict[str, Any], today: datetime.date) -> bool:
    """May INDstocks' futures OI change earn points today? Not when the nearest expiry is near, or is not known."""
    if SCORE_BROKER_FUTURES is not None:
        return SCORE_BROKER_FUTURES
    left = [(datetime.date.fromisoformat(e) - today).days for e in fut.get("by_expiry") or {}]
    return bool(left) and min(left) > ROLLOVER_DAYS


def choppy_reason(ctx: Dict[str, Any]) -> Optional[str]:
    """Why the market counts as choppy, or None (also None when the data is missing: never guessed)."""
    code = str(ctx.get("regime") or "").upper()
    if code in ("CHOPPY", "CHOPPY_DIVERGENT"):
        return f"Market Trend reports {code.replace('_', ' ')}"
    return None


def relative_volume(bars: List[Dict[str, Any]], n: int = 20) -> Optional[float]:
    """Latest daily volume / average of the n days before it; None if the data is missing (never guessed)."""
    if len(bars) < n + 1:
        return None
    avg = sum(b.get("v") or 0 for b in bars[-n - 1:-1]) / n
    last = bars[-1].get("v") or 0
    if avg <= 0 or last <= 0:
        return None
    return last / avg


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


# Futures OI change (from yesterday's close) that earns the full points; smaller changes earn proportionally less.
# 3 % is a judgement, not a proven number: it is a large day (about one day in five). On NSE's daily futures history
# (33 stocks, Dec 2025 - Dec 2026, 8,644 stock-days) no size of change told the next 1 or 5 days' direction better than a
# coin toss, so no "best" value exists there. BTST_OI_FULL_PCT changes it.
OI_FULL_PCT = float(os.getenv("BTST_OI_FULL_PCT", "3"))
BUILDUP_MAX = {"LONG BUILD-UP": 15, "SHORT COVERING": 7, "LONG UNWINDING": -7, "SHORT BUILD-UP": -15}


def buildup_label(price_chg: Optional[float], oi_chg: Optional[float]) -> Optional[str]:
    if price_chg is None or oi_chg is None:
        return None
    if oi_chg >= 0:
        return "LONG BUILD-UP" if price_chg >= 0 else "SHORT BUILD-UP"
    return "SHORT COVERING" if price_chg >= 0 else "LONG UNWINDING"


def oi_strength(oi_chg: Optional[float]) -> float:
    """0 (no change) to 1 (OI_FULL_PCT or more)."""
    return min(1.0, abs(oi_chg or 0) / OI_FULL_PCT) if OI_FULL_PCT > 0 else 1.0


def buildup_points(label: Optional[str], oi_chg: Optional[float]) -> int:
    pts = BUILDUP_MAX.get(label or "", 0) * oi_strength(oi_chg)
    return int(math.copysign(math.floor(abs(pts) + 0.5), pts))


def oi_before(oi: float, chg_pct: Optional[float]) -> float:
    """Yesterday's OI from today's and INDstocks' open_interest_change, which is a percentage (24-Dec-2026: 79.53 on
    1,364,925; OI moves in whole lots, so that cannot be a number of contracts). Left out of the reply when zero."""
    pct = chg_pct or 0.0
    return oi / (1 + pct / 100) if pct > -100 else oi


def _ema(vals: List[float], n: int) -> List[float]:
    k, out = 2.0 / (n + 1), []
    e = vals[0]
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def _rsi(closes: List[float], n: int = 14) -> Optional[float]:
    if len(closes) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


# ----------------------------------------------------------------------------------------------- the engine
class BTSTEngine:
    def __init__(self, auth_headers: Callable[[], Optional[Dict[str, str]]], resolve_equity: Callable[[str], Optional[str]],
                 candles_15m: Callable[[str], List[Dict[str, Any]]], instruments: Callable[[], List[Dict[str, Any]]]):
        self.auth_headers = auth_headers
        self.resolve_equity = resolve_equity
        self.candles_15m = candles_15m
        self.instruments = instruments
        self.nse = NSEClient()
        self.state: Dict[str, Any] = {"status": "idle"}
        self._lock = threading.Lock()
        self._daily_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self.diag: Dict[str, Any] = {}
        self.futures_misses = 0
        self.stock_futures: Callable[[str], List[Dict[str, str]]] = lambda sym: []   # set by the service
        self._broker_futures: Optional[Dict[str, Dict[str, Any]]] = None              # one read per research run
        self.events_ok = False
        self.results: Dict[str, Any] = {}      # company results dates, read once a day

    # ---- option contracts (from the INDstocks instrument master) --------------------------------------
    def contracts(self) -> Dict[str, Dict[str, Any]]:
        """{ticker: {"lot": n, "rows": [...]}} for stock options; ticker parsed from e.g. BAJAJ-AUTO-Dec2026-9000-CE."""
        out: Dict[str, Dict[str, Any]] = {}
        for it in self.instruments():
            m = re.match(r"^(.*)-[A-Z][a-z]{2}\d{4}-", str(it.get("trading_symbol") or ""))
            if not m:
                continue
            tk = m.group(1).upper()
            d = out.setdefault(tk, {"lot": it.get("lot_units"), "rows": []})
            d["rows"].append(it)
        return out

    def pick_expiry(self, rows: List[Dict[str, Any]], today: datetime.date) -> Optional[str]:
        """Nearest monthly expiry (dates come from the broker's contract list, downloaded fresh every day,
        so exchange changes to the expiry day - e.g. a holiday moving it - are followed automatically)."""
        exps = sorted({r["expiry"] for r in rows if r.get("expiry")})
        for e in exps:
            try:
                if datetime.date.fromisoformat(e) >= today:
                    return e
            except ValueError:
                continue
        return None

    # ---- inputs ----------------------------------------------------------------------------------------
    def daily_bars(self, sym: str) -> List[Dict[str, Any]]:
        """~120 daily bars from INDstocks; falls back to daily bars built from the stored 15m candles."""
        hit = self._daily_cache.get(sym)
        if hit and time.time() - hit[0] < 1800:
            return hit[1]
        bars: List[Dict[str, Any]] = []
        code, headers = self.resolve_equity(sym), self.auth_headers()
        if code and headers:
            end = int(time.time() * 1000)
            try:
                r = None
                for ep in getattr(self, "_daily_eps", None) or ("1day", "1d", "day", "daily", "1D"):
                    r = requests.get(INDSTOCKS + f"/market/historical/{ep}", headers=headers, timeout=10,
                                     params={"scrip-codes": code, "start_time": end - 200 * 86400 * 1000, "end_time": end})
                    self.diag.setdefault("daily_http", {})[ep] = r.status_code
                    if r.status_code == 200:
                        self._daily_eps = (ep,)
                        break
                if r is not None and r.status_code == 200:
                    raw = ((r.json().get("data") or {}).get(code) or {}).get("candles") or []
                    if raw and "daily_sample" not in self.diag:
                        self.diag["daily_sample"] = str(raw[:2])[:300]
                    for c in raw:
                        if isinstance(c, dict):
                            g = lambda a, b: c.get(a) if c.get(a) is not None else c.get(b)
                            bars.append({"t": c.get("ts") or c.get("time") or c.get("timestamp"), "o": _f(g("o", "open")),
                                         "h": _f(g("h", "high")), "l": _f(g("l", "low")), "c": _f(g("c", "close")),
                                         "v": _f(g("v", "volume")) or 0})
                        elif isinstance(c, (list, tuple)) and len(c) >= 5:
                            bars.append({"t": c[0], "o": _f(c[1]), "h": _f(c[2]), "l": _f(c[3]), "c": _f(c[4]),
                                         "v": _f(c[5]) if len(c) > 5 else 0})
                else:
                    logger.info("Daily history %s -> HTTP %s", sym, r.status_code)
            except (requests.RequestException, ValueError) as exc:
                logger.info("Daily history %s failed: %s", sym, type(exc).__name__)
        bars = sorted([b for b in bars if b["c"] and b["h"] and b["l"]], key=lambda b: float(b["t"] or 0))
        if len(bars) < 30:  # NSE daily history (last ~5 months)
            to = datetime.datetime.now(IST).date()
            fr = to - datetime.timedelta(days=160)
            d = self.nse.get(f"/api/historical/cm/equity?symbol={requests.utils.quote(sym)}&series=[%22EQ%22]"
                             f"&from={fr.strftime('%d-%m-%Y')}&to={to.strftime('%d-%m-%Y')}") or {}
            rows = d.get("data") if isinstance(d, dict) else None
            if rows and "nse_hist_keys" not in self.diag:
                self.diag["nse_hist_keys"] = sorted(rows[0].keys())[:30]
            nb = []
            for x in rows or []:
                c = _f(x.get("CH_CLOSING_PRICE") or x.get("close"))
                if c:
                    nb.append({"t": x.get("CH_TIMESTAMP") or x.get("mTIMESTAMP"), "o": _f(x.get("CH_OPENING_PRICE")),
                               "h": _f(x.get("CH_TRADE_HIGH_PRICE")), "l": _f(x.get("CH_TRADE_LOW_PRICE")), "c": c,
                               "v": _f(x.get("CH_TOT_TRADED_QTY")) or 0})
            nb.sort(key=lambda b: str(b["t"]))
            try:
                nb.sort(key=lambda b: datetime.datetime.strptime(str(b["t"])[:10], "%Y-%m-%d"))
            except ValueError:
                pass
            if len(nb) >= 30 and all(b["h"] and b["l"] for b in nb):
                bars = nb
        if len(bars) < 30:  # fallback: build days from 15m candles
            days: Dict[str, Dict[str, Any]] = {}
            for c in self.candles_15m(sym):
                ts = c.get("timestamp") or c.get("time") or c.get("ts")
                try:
                    ts = float(ts)
                    ts = ts / 1000 if ts > 1e11 else ts
                except (TypeError, ValueError):
                    continue
                d = datetime.datetime.fromtimestamp(ts, IST).date().isoformat()
                o, h, l, cl = _f(c.get("open")), _f(c.get("high")), _f(c.get("low")), _f(c.get("close"))
                if not cl:
                    continue
                b = days.setdefault(d, {"t": d, "o": o, "h": h, "l": l, "c": cl, "v": 0})
                b["h"], b["l"], b["c"] = max(b["h"], h), min(b["l"], l), cl
                b["v"] += _f(c.get("volume")) or 0
            bars = [days[k] for k in sorted(days)]
        self._daily_cache[sym] = (time.time(), bars)
        return bars

    def market_context(self) -> Dict[str, Any]:
        ctx: Dict[str, Any] = {"regime": None, "cti": None, "vix": None, "sectors": {}}
        try:
            d = requests.get(BREADTH_URL + "/api/breadth", timeout=20).json()
            reg = (d.get("market_regime") or {})
            ctx["regime"] = (reg.get("trend") or {}).get("code") or reg.get("regime")
            ctx["cti"] = reg.get("score") or (reg.get("trend") or {}).get("score")
            ctx["vix"] = _f(((d.get("broad_market") or {}).get("vix") or {}).get("value"))
        except Exception as exc:
            logger.info("Breadth context failed: %s", type(exc).__name__)
        idx = self.nse.get("/api/allIndices") or {}
        ctx["sector_source"] = "NSE" if idx.get("data") else None
        for row in idx.get("data") or []:
            name = str(row.get("index") or row.get("indexSymbol") or "").upper()
            ctx["sectors"][name] = _f(row.get("percentChange"))
            if name == "INDIA VIX" and ctx["vix"] is None:
                ctx["vix"] = _f(row.get("last"))
        if not ctx["sectors"]:
            ctx["sectors"], vix = self.sectors_from_broker()
            ctx["sector_source"] = "INDstocks" if ctx["sectors"] else None
            ctx["vix"] = ctx["vix"] if ctx["vix"] is not None else vix
        return ctx

    # ---- backup source: INDstocks quotes ---------------------------------------------------------------
    def broker_quotes(self, codes: List[str]) -> Dict[str, Dict[str, Any]]:
        """Full quotes by code. INDstocks leaves out fields that are zero."""
        headers, out = self.auth_headers() if codes else None, {}
        for i in range(0, len(codes) if headers else 0, 100):
            try:
                r = requests.get(INDSTOCKS + "/market/quotes/full", headers=headers, timeout=10,
                                 params={"scrip-codes": ",".join(codes[i:i + 100])})
                if r.status_code == 200:
                    out.update(r.json().get("data") or {})
            except (requests.RequestException, ValueError) as exc:
                logger.info("INDstocks quotes failed: %s", type(exc).__name__)
        return out

    def sectors_from_broker(self) -> Tuple[Dict[str, float], Optional[float]]:
        """({NSE sector index: today's move in %}, India VIX). Indices INDstocks does not list go to the diag."""
        headers = self.auth_headers()
        if not headers:
            return {}, None
        plain = lambda name: re.sub(r"[^A-Z0-9]", "", name.upper())
        today = datetime.datetime.now(IST).date()
        if getattr(self, "_index_codes", (None,))[0] != today:
            codes: Dict[str, str] = {}
            try:
                r = requests.get(INDSTOCKS + "/market/instruments", headers=headers, timeout=20, params={"source": "index"})
                for line in (r.text if r.status_code == 200 else "").splitlines()[1:]:
                    cells = [c.strip().strip('"') for c in line.split(",")]     # EXCH, index name, SECURITY_ID
                    if len(cells) >= 3 and cells[0].upper() == "NSE" and cells[2].isdigit():
                        codes[plain(cells[1])] = "NIDX_" + cells[2]
            except requests.RequestException as exc:
                logger.info("INDstocks index list failed: %s", type(exc).__name__)
            if codes:
                self._index_codes = (today, codes)
        known = getattr(self, "_index_codes", (None, {}))[1]
        wanted = {n: next((known[plain(x)] for x in (n, *INDEX_ALIASES.get(n, ())) if plain(x) in known), None)
                  for n in sorted(set(UNIVERSE.values()))}
        self.diag["sectors_not_found"] = [n for n, c in wanted.items() if not c]
        if self.diag["sectors_not_found"]:
            self.diag["index_names"] = sorted(n for n in known if n.startswith("NIFTY"))[:200]
        q = self.broker_quotes(sorted({c for c in wanted.values() if c} | {VIX_CODE}))
        out = {}
        for name, code in wanted.items():
            last, prev = _f((q.get(code) or {}).get("live_price")), _f((q.get(code) or {}).get("prev_close"))
            if last and prev:
                out[name] = round(100 * (last - prev) / prev, 2)
        return out, _f((q.get(VIX_CODE) or {}).get("live_price"))

    def _read_broker_futures(self) -> Dict[str, Dict[str, Any]]:
        """Quotes of every BTST stock future, all live expiries, in one call per research run."""
        if self._broker_futures is None:
            today = datetime.datetime.now(IST).date().isoformat()
            codes = [f["scrip_code"] for s in UNIVERSE if s not in INDEX_SYMBOLS for f in self.stock_futures(s) if f["expiry"] >= today]
            self._broker_futures = self.broker_quotes(codes)
            sample = next(iter(self._broker_futures.values()), None)
            if sample:
                self.diag["broker_future_sample"] = {k: sample.get(k) for k in ("live_price", "prev_close", "open_interest", "open_interest_change")}
        return self._broker_futures

    def broker_futures_oi(self, sym: str) -> Dict[str, float]:
        q = self._read_broker_futures()
        oi = {f["expiry"]: _f((q.get(f["scrip_code"]) or {}).get("open_interest")) for f in self.stock_futures(sym)}
        return {e: v for e, v in oi.items() if v}

    def futures_from_broker(self, sym: str, day_chg: Optional[float]) -> Dict[str, Any]:
        """Same measure as NSE's: OI of all expiries now against yesterday. Yesterday comes from INDstocks'
        open_interest_change: on 24-Dec-2026 it gave NSE's official closing OI of the day before for all 33 stocks. Our own
        15:36 figures are only the backup: they are counted before NSE's evening netting (10-36 % too high in expiry week).
        {} when neither is there."""
        q, now = self._read_broker_futures(), self.broker_futures_oi(sym)
        if not now:
            return {}
        saved = oi_history.previous_futures(self._saved_oi(), sym, datetime.datetime.now(IST).date())
        both = [e for e in now if e in saved]
        if any(_f(x.get("open_interest_change")) for x in q.values()):    # a zero change is left out of the reply
            oi = sum(now.values())
            was = sum(oi_before(now[f["expiry"]], _f((q.get(f["scrip_code"]) or {}).get("open_interest_change")))
                      for f in self.stock_futures(sym) if f["expiry"] in now)
        elif both:
            oi, was = sum(now[e] for e in both), sum(saved[e] for e in both)
        else:
            return {}
        near = next((q[f["scrip_code"]] for f in self.stock_futures(sym) if f["expiry"] in now), {})
        last, prev = _f(near.get("live_price")), _f(near.get("prev_close"))
        pchg = day_chg if day_chg is not None else (100 * (last - prev) / prev if last and prev else None)
        if was <= 0 or pchg is None:
            return {}
        oichg = round(100.0 * (oi - was) / was, 2)
        return {"price_chg_pct": round(pchg, 2), "oi_chg_pct": oichg, "buildup": buildup_label(pchg, oichg), "price": last,
                "oi": sum(now.values()), "scope": "futures", "source": "INDstocks",
                "by_expiry": {f["expiry"]: [now[f["expiry"]], _f((q.get(f["scrip_code"]) or {}).get("open_interest_change"))]
                              for f in self.stock_futures(sym) if f["expiry"] in now}}

    def events(self) -> Dict[str, List[str]]:
        """Results / board meetings in the next 8 days per symbol: NSE's event calendar when it answers, and the results
        dates read once a day from Arthneeti (NSE refuses this server)."""
        out: Dict[str, List[str]] = {}
        data = self.nse.get("/api/event-calendar")
        self.events_ok = data is not None
        data = data or []
        rows = data if isinstance(data, list) else (data.get("data") or [])
        today = datetime.datetime.now(IST).date()
        for r in rows:
            sym = str(r.get("symbol") or "").upper()
            if sym not in UNIVERSE:
                continue
            try:
                d = datetime.datetime.strptime(str(r.get("date") or "")[:11], "%d-%b-%Y").date()
            except ValueError:
                continue
            if 0 <= (d - today).days <= 8:
                out.setdefault(sym, []).append(f"{d.strftime('%d %b')}: {str(r.get('purpose') or r.get('bm_desc') or 'event')[:60]}")
        self.results = results_dates.today_dates()
        self.events_ok = self.events_ok or bool(self.results.get("ok"))
        for sym, info in (self.results.get("stocks") or {}).items():
            if info.get("status") != "announced" or sym not in UNIVERSE:
                continue
            d = datetime.date.fromisoformat(info["date"])
            if 0 <= (d - today).days <= 8 and not any("result" in e.lower() for e in out.get(sym, [])):
                out.setdefault(sym, []).append(f"{d.strftime('%d %b')}: company results ({results_dates.SOURCE})")
        return out

    def news(self, sym: str) -> Dict[str, Any]:
        if sym in INDEX_SYMBOLS:
            return {"count": 0, "score": 0, "headlines": []}
        q = {"M&M": "Mahindra and Mahindra", "BAJAJ-AUTO": "Bajaj Auto", "LT": "Larsen Toubro", "MCX": "MCX India share",
             "BSE": "BSE Ltd share"}.get(sym, sym)
        url = ("https://news.google.com/rss/search?q=" + requests.utils.quote(f"{q} stock when:2d")
               + "&hl=en-IN&gl=IN&ceid=IN:en")
        heads: List[str] = []
        try:
            r = requests.get(url, timeout=10, headers={"User-Agent": NSE_HEADERS["User-Agent"]})
            if r.status_code == 200:
                for item in ET.fromstring(r.content).iter("item"):
                    t = (item.findtext("title") or "").strip()
                    if t:
                        heads.append(t)
        except Exception as exc:
            logger.info("News %s failed: %s", sym, type(exc).__name__)
        score, hits = 0, []
        for h in heads[:15]:
            low = h.lower()
            p = sum(1 for w in POS_WORDS if w in low)
            n = sum(1 for w in NEG_WORDS if w in low)
            if p or n:
                score += (1 if p > n else -1 if n > p else 0)
                hits.append(h[:120])
        return {"count": len(heads), "score": score, "headlines": hits[:4] or [h[:120] for h in heads[:3]]}

    def oi_spurts(self) -> Dict[str, Dict[str, Any]]:
        """OI today vs yesterday for every F&O stock, futures and options TOGETHER (NSE live analysis, one call per run).
        Only the backup for futures()."""
        d = self.nse.get("/api/live-analysis-oi-spurts-underlyings") or {}
        rows = d.get("data") if isinstance(d, dict) else (d if isinstance(d, list) else [])
        if rows and "oi_spurts_keys" not in self.diag:
            self.diag["oi_spurts_keys"] = sorted(rows[0].keys())[:20]
        out = {}
        for r in rows or []:
            sym = str(r.get("symbol") or "").upper()
            lat, prev = _f(r.get("latestOI")), _f(r.get("prevOI"))
            pct = _f(r.get("pctChangeInOI")) or _f(r.get("avgInOI"))
            if pct is None and lat and prev:
                pct = 100.0 * (lat - prev) / prev
            out[sym] = {"oi_chg_pct": round(pct, 2) if pct is not None else None,
                        "price": _f(r.get("underlyingValue"))}
        return out

    def futures(self, sym: str) -> Dict[str, Any]:
        """Change in futures OI since yesterday, all expiries added up (so rolling into the next month is not read
        as closing). If NSE does not give it, INDstocks' futures are used; failing that, NSE's OI-spurts figure, which
        mixes in options: scope says so."""
        if sym in INDEX_SYMBOLS:
            return {}
        day_chg = getattr(self, "_day_chg", {}).get(sym)
        d = {}
        if self.futures_misses < 3:     # three misses in a row: NSE is not answering, do not hold up the picks
            d = self.nse.get("/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolDerivativesData&symbol="
                             + requests.utils.quote(sym, safe="") + "&instrumentType=FUT") or {}
        futs = [f for f in (d.get("data") if isinstance(d, dict) else None) or []
                if str(f.get("instrumentType") or "").startswith("FUT") and _f(f.get("openInterest"))]
        self.futures_misses = 0 if futs else self.futures_misses + 1
        if futs:
            def exp(f):
                try:
                    return datetime.datetime.strptime(str(f.get("expiryDate")), "%d-%b-%Y")
                except ValueError:
                    return datetime.datetime.max
            near = min(futs, key=exp)
            oi = sum(_f(f["openInterest"]) for f in futs)
            chg = sum(_f(f.get("changeinOpenInterest")) or 0 for f in futs)
            pchg = day_chg if day_chg is not None else _f(near.get("pchange"))
            if oi - chg > 0 and pchg is not None:
                oichg = round(100.0 * chg / (oi - chg), 2)
                return {"price_chg_pct": round(pchg, 2), "oi_chg_pct": oichg, "buildup": buildup_label(pchg, oichg),
                        "price": _f(near.get("lastPrice")), "oi": oi, "scope": "futures", "source": "NSE"}
        backup = self.futures_from_broker(sym, day_chg)
        if backup:
            return backup
        sp = (getattr(self, "_spurts", None) or {}).get(sym) or {}
        if sp.get("oi_chg_pct") is not None and day_chg is not None:
            return {"price_chg_pct": day_chg, "oi_chg_pct": sp["oi_chg_pct"], "price": sp.get("price"),
                    "buildup": buildup_label(day_chg, sp["oi_chg_pct"]), "scope": "futures+options", "source": "NSE"}
        return {}

    def chain(self, sym: str, expiry_iso: str) -> Dict[str, Any]:
        exp = datetime.date.fromisoformat(expiry_iso).strftime("%d-%b-%Y")
        kind = "Indices" if sym in INDEX_SYMBOLS else "Equity"
        d = self.nse.get(f"/api/option-chain-v3?type={kind}&symbol={requests.utils.quote(sym)}&expiry={exp}") or {}
        rec = d.get("records") or {}
        rows = rec.get("data") or []
        spot = _f(rec.get("underlyingValue"))
        strikes = []
        for r in rows:
            k = _f(r.get("strikePrice"))
            if k is None:
                continue
            ce, pe = r.get("CE") or {}, r.get("PE") or {}
            spot = spot or _f(ce.get("underlyingValue")) or _f(pe.get("underlyingValue"))
            strikes.append({"k": k,
                            "ce": {"ltp": _f(ce.get("lastPrice")), "oi": _f(ce.get("openInterest")) or 0,
                                   "doi": _f(ce.get("changeinOpenInterest")) or 0, "iv": _f(ce.get("impliedVolatility")),
                                   "vol": _f(ce.get("totalTradedVolume")) or 0},
                            "pe": {"ltp": _f(pe.get("lastPrice")), "oi": _f(pe.get("openInterest")) or 0,
                                   "doi": _f(pe.get("changeinOpenInterest")) or 0, "iv": _f(pe.get("impliedVolatility")),
                                   "vol": _f(pe.get("totalTradedVolume")) or 0}})
        strikes.sort(key=lambda x: x["k"])
        if not strikes or not spot:
            fb = self.chain_from_broker(sym, expiry_iso)
            if fb.get("strikes"):
                return fb
            return {"spot": spot, "strikes": []}
        return self._chain_summary(spot, strikes, "NSE")

    def chain_from_broker(self, sym: str, expiry_iso: str) -> Dict[str, Any]:
        """Fallback when NSE's option chain does not answer: prices and OI from INDstocks quotes. The change in OI
        comes from INDstocks' open_interest_change, or else from yesterday's saved figures. With neither, doi_known is
        False."""
        info = getattr(self, "_contracts_cache", {}).get(sym)
        headers = self.auth_headers()
        code = self.resolve_equity(sym)
        if not info or not headers or not code:
            return {"strikes": []}
        try:
            r = requests.get(INDSTOCKS + "/market/quotes/full", headers=headers, timeout=8, params={"scrip-codes": code})
            spot = _f(((r.json().get("data") or {}).get(code) or {}).get("live_price")) if r.status_code == 200 else None
        except Exception:
            spot = None
        if not spot:
            return {"strikes": []}
        rows = [x for x in info["rows"] if x.get("expiry") == expiry_iso and abs(x["strike"] - spot) / spot <= 0.12]
        by_code = {x["scrip_code"]: x for x in rows}
        quotes: Dict[str, Dict[str, Any]] = {}
        codes = list(by_code)
        for i in range(0, len(codes), 25):
            try:
                rr = requests.get(INDSTOCKS + "/market/quotes/full", headers=headers, timeout=10,
                                  params={"scrip-codes": ",".join(codes[i:i + 25])})
                if rr.status_code == 200:
                    quotes.update(rr.json().get("data") or {})
            except Exception:
                pass
            time.sleep(0.2)
        table: Dict[float, Dict[str, Any]] = {}
        for c, x in by_code.items():
            q = quotes.get(c) or {}
            leg = "ce" if x["opt_type"] == "CE" else "pe"
            t = table.setdefault(x["strike"], {"k": x["strike"], "ce": {"ltp": None, "oi": 0, "doi": 0, "iv": None, "vol": 0},
                                               "pe": {"ltp": None, "oi": 0, "doi": 0, "iv": None, "vol": 0}})
            t[leg] = {"ltp": _f(q.get("live_price")), "oi": _f(q.get("open_interest")) or 0, "doi": 0,
                      "doi_broker": _f(q.get("open_interest_change")), "iv": _f(q.get("iv")), "vol": _f(q.get("volume"))}   # left out by INDstocks when nobody traded: never counted as traded
        strikes = sorted(table.values(), key=lambda x: x["k"])
        if not strikes:
            return {"strikes": []}
        known = any(s[leg].get("doi_broker") for s in strikes for leg in ("ce", "pe"))
        prev = {} if known else self.previous_oi(sym, expiry_iso)
        for s in strikes:
            for leg in ("ce", "pe"):
                was = (prev.get(s["k"]) or {}).get(leg)
                if was and s[leg]["oi"]:        # a saved 0 is a quote that was missing that day, not an empty strike
                    s[leg]["doi"], known = s[leg]["oi"] - was, True
                elif not prev and known:
                    s[leg]["doi"] = s[leg]["oi"] - oi_before(s[leg]["oi"], s[leg].get("doi_broker"))
        return {**self._chain_summary(spot, strikes, "broker"), "doi_known": known}

    def previous_oi(self, sym: str, expiry_iso: str) -> Dict[float, Dict[str, float]]:
        """Yesterday's option OI of one stock from the Journal."""
        return oi_history.previous(self._saved_oi(), sym, expiry_iso, datetime.datetime.now(IST).date())

    def _saved_oi(self) -> List[Dict[str, Any]]:
        """The last market day's saved OI; read once a day, only when the backup source is needed."""
        today = datetime.datetime.now(IST).date()
        cached = getattr(self, "_prev_oi", None)
        if not cached or cached[0] != today:
            tried = getattr(self, "_prev_oi_tried", 0.0)
            if time.time() - tried < 120:       # the Journal did not answer a moment ago: do not wait for it per stock
                return []
            self._prev_oi_tried = time.time()
            rows = oi_history.load(oi_history.previous_market_day(today))
            if rows is None:
                return []
            cached = self._prev_oi = (today, rows)
        return cached[1]

    @staticmethod
    def _chain_summary(spot: float, strikes: List[Dict[str, Any]], source: str) -> Dict[str, Any]:
        ce_oi = sum(s["ce"]["oi"] for s in strikes)
        pe_oi = sum(s["pe"]["oi"] for s in strikes)
        atm = min(strikes, key=lambda s: abs(s["k"] - spot))
        call_wall = max((s for s in strikes if s["k"] >= spot), key=lambda s: s["ce"]["oi"], default=None)
        put_wall = max((s for s in strikes if s["k"] <= spot), key=lambda s: s["pe"]["oi"], default=None)
        ivs = [x for x in (atm["ce"]["iv"], atm["pe"]["iv"]) if x]
        return {"spot": spot, "strikes": strikes, "source": source, "pcr": round(pe_oi / ce_oi, 2) if ce_oi else None,
                "ce_doi": sum(s["ce"]["doi"] for s in strikes), "pe_doi": sum(s["pe"]["doi"] for s in strikes),
                "call_wall": call_wall["k"] if call_wall else None, "put_wall": put_wall["k"] if put_wall else None,
                "atm_iv": round(sum(ivs) / len(ivs), 1) if ivs else None}

    # ---- scoring --------------------------------------------------------------------------------------
    def analyse(self, sym: str, info: Dict[str, Any], ctx: Dict[str, Any], events: Dict[str, List[str]],
                today: datetime.date) -> Dict[str, Any]:
        res: Dict[str, Any] = {"symbol": sym, "lot": info.get("lot"), "parts": {}, "notes": [], "flags": []}
        parts = res["parts"]
        expiry = self.pick_expiry(info["rows"], today)
        res["expiry"] = expiry
        if expiry:
            exp_d = datetime.date.fromisoformat(expiry)
            days_left = (exp_d - today).days
            exit_by = exp_d - datetime.timedelta(days=NO_CALL_DAYS)
            res.update({"days_to_expiry": days_left, "exit_by": exit_by.isoformat()})
            if days_left <= NO_CALL_DAYS:
                res["no_call"] = f"expiry in {days_left} day(s) - no calls in the last {NO_CALL_DAYS} days before expiry"
                res["flags"].append(res["no_call"])
            elif days_left < SHORT_EXPIRY_DAYS:
                res["flags"].append(f"EXPIRES IN {days_left} DAYS - cannot be held 7 days; exit by {exit_by.strftime('%d %b')}")

        # 1. technicals (max +/-35)
        bars = self.daily_bars(sym)
        tech, tnotes = 0, []
        if len(bars) >= 22:
            closes = [b["c"] for b in bars]
            e20, e50 = _ema(closes, 20)[-1], _ema(closes, 50)[-1] if len(closes) >= 50 else None
            c, prev = bars[-1], bars[-2]
            if e50 and c["c"] > e20 > e50:
                tech += 10; tnotes.append("above rising EMA20/50")
            elif e50 and c["c"] < e20 < e50:
                tech -= 10; tnotes.append("below falling EMA20/50")
            elif c["c"] > e20:
                tech += 4; tnotes.append("above EMA20")
            else:
                tech -= 4; tnotes.append("below EMA20")
            if c["c"] > prev["h"]:
                tech += 7; tnotes.append("closed above yesterday's high")
            elif c["c"] < prev["l"]:
                tech -= 7; tnotes.append("closed below yesterday's low")
            rng = (c["h"] - c["l"]) or 1
            pos = (c["c"] - c["l"]) / rng
            if pos >= 0.75:
                tech += 5; tnotes.append("closing near day high")
            elif pos <= 0.25:
                tech -= 5; tnotes.append("closing near day low")
            r = _rsi(closes)
            if r is not None:
                res["rsi"] = round(r, 1)
                if 55 <= r <= 72:
                    tech += 5
                elif 28 <= r <= 45:
                    tech -= 5
                elif r > 78 or r < 22:
                    res["flags"].append(f"RSI {r:.0f} stretched")
            trs = [max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])) for p, b in zip(bars[-15:-1], bars[-14:])]
            res["atr_pct"] = round(100 * sum(trs) / len(trs) / c["c"], 2) if trs else None
            res["day_chg_pct"] = round(100 * (c["c"] - prev["c"]) / prev["c"], 2)
        else:
            res["flags"].append("not enough daily history")
        m15 = self.candles_15m(sym)[-8:]
        if len(m15) >= 5:
            first, last = _f(m15[-5].get("close")), _f(m15[-1].get("close"))
            if first and last:
                hr = 100 * (last - first) / first
                res["last_hour_pct"] = round(hr, 2)
                if hr >= 0.3:
                    tech += 5; tnotes.append(f"last hour +{hr:.1f}%")
                elif hr <= -0.3:
                    tech -= 5; tnotes.append(f"last hour {hr:.1f}%")
        parts["technical"] = max(-35, min(35, tech))
        res["notes"] += tnotes

        # 2. futures build-up (+/-15)
        self.__dict__.setdefault("_day_chg", {})[sym] = res.get("day_chg_pct")
        fut = self.futures(sym)
        res["futures"] = fut
        unscored = res["futures_unscored"] = fut.get("source") == "INDstocks" and not broker_futures_usable(fut, today)
        parts["futures_oi"] = 0 if unscored else buildup_points(fut.get("buildup"), fut.get("oi_chg_pct"))
        oi_notes = res["oi_notes"] = []   # always reach the Journal, whatever else is cut
        if unscored:
            oi_notes.append("INDstocks futures OI not scored: unreliable in the days before expiry")
            res["flags"].append(oi_notes[-1])
        elif fut.get("buildup"):
            oi_notes.append(f"futures: {fut['buildup'].lower()} (price {fut.get('price_chg_pct')}%, OI {fut.get('oi_chg_pct')}%)")
            res["notes"].append(oi_notes[-1])
            if fut.get("scope") == "futures+options":
                res["flags"].append("futures-only OI not available: used NSE's figure for futures and options together")
        elif sym not in INDEX_SYMBOLS:
            oi_notes.append("futures OI missing, scored 0")
            res["flags"].append(oi_notes[-1])

        # 3. option chain (+/-20)
        ch = self.chain(sym, expiry) if expiry else {"strikes": []}
        res["chain"] = {k: ch.get(k) for k in ("spot", "pcr", "ce_doi", "pe_doi", "call_wall", "put_wall", "atm_iv", "source", "doi_known")}
        oc = 0
        spot = ch.get("spot")
        if ch.get("strikes") and spot:
            pcr = ch.get("pcr")
            if pcr is not None:
                oc += 5 if pcr >= 1.2 else (-5 if pcr <= 0.7 else 0)
            ce_d, pe_d = ch.get("ce_doi") or 0, ch.get("pe_doi") or 0
            if pe_d > 0 and pe_d > 1.3 * max(ce_d, 0):
                oc += 8; res["notes"].append("fresh put writing (support)")
            elif ce_d > 0 and ce_d > 1.3 * max(pe_d, 0):
                oc -= 8; res["notes"].append("fresh call writing (resistance)")
            if ch.get("doi_known") is False:
                oi_notes.append("fresh option writing not checked")
                res["flags"].append("backup option data without yesterday's OI: fresh option writing not checked")
            cw, pw = ch.get("call_wall"), ch.get("put_wall")
            if cw and (cw - spot) / spot <= 0.015:
                oc -= 4; res["notes"].append(f"call OI wall close above at {cw:g}")
            if pw and (spot - pw) / spot <= 0.015:
                oc += 4; res["notes"].append(f"put OI wall close below at {pw:g}")
            if ch.get("atm_iv") and ch["atm_iv"] >= 45:
                res["flags"].append(f"IV high ({ch['atm_iv']}%) - options expensive")
        else:
            res["flags"].append("option chain unavailable")
        parts["option_chain"] = max(-20, min(20, oc))

        # 4. market breadth (+/-10) and 5. sector heatmap (+/-10)
        parts["market_breadth"] = {"STRONG_UPTREND": 10, "UPTREND": 5, "DOWNTREND": -5, "STRONG_DOWNTREND": -10}.get(
            str(ctx.get("regime") or "").upper(), 0)
        sec_name = UNIVERSE.get(sym)
        sec = ctx["sectors"].get(sec_name or "", None)
        res["sector"] = {"index": sec_name, "chg_pct": sec}
        if sec is None:
            res["flags"].append("sector move missing, scored 0")
        res["backup"] = [name for name, used in (("futures OI", fut.get("source") == "INDstocks" and not unscored),
                                                 ("option data", ch.get("source") == "broker"),
                                                 ("sector move", sec is not None and ctx.get("sector_source") == "INDstocks")) if used]
        parts["sector"] = 0 if sec is None else int(max(-10, min(10, round(sec * 6))))

        if sym not in INDEX_SYMBOLS:
            rd = (self.results.get("stocks") or {}).get(sym) or {}
            res["results_status"], res["results_date"] = rd.get("status") or "unknown", results_dates.label(rd)
            res["results_source"] = f"{results_dates.SOURCE}, as of {self.results['as_of']}" if self.results.get("ok") else "NO DATA"

        # 6. news (+/-10)
        nw = self.news(sym)
        res["news"] = nw
        parts["news"] = int(max(-10, min(10, nw["score"] * 4)))

        # choppy-market filter: nothing is validated while the market is going sideways
        if BLOCK_CHOPPY:
            why = choppy_reason(ctx)
            if why and not res.get("no_call"):
                res["no_call"] = f"choppy market - {why}; no calls until a trend forms"
                res["flags"].append(res["no_call"])
            elif not ctx.get("regime"):
                res["flags"].append("market trend data missing - choppy filter not applied")

        # volume filter: no call on a stock trading on thin volume
        rv = relative_volume(bars)
        res["rel_volume"] = round(rv, 2) if rv is not None else None
        if MIN_REL_VOL > 0:
            if rv is None:
                res["flags"].append("volume data missing - filter not applied")
            elif rv < MIN_REL_VOL and not res.get("no_call"):
                res["no_call"] = f"volume {rv:.1f}x its 20-day average, below the {MIN_REL_VOL:.1f}x filter"
                res["flags"].append(res["no_call"])

        total = sum(parts.values())
        direction = "CE" if total > 0 else "PE"
        confidence = abs(total)
        # 7. risk flags
        if ctx.get("vix") and ctx["vix"] >= 20:
            confidence -= 10; res["flags"].append(f"India VIX {ctx['vix']:.1f} - volatile market")
        if events.get(sym):
            confidence -= 15; res["flags"].append("event in holding window: " + "; ".join(events[sym]))
        if any("stretched" in f for f in res["flags"]):
            confidence -= 5
        # direction must agree with at least two of: technicals, futures, option chain
        sign = 1 if total > 0 else -1
        if sym in INDEX_SYMBOLS:  # no futures-OI / news for the index: technicals and the option chain must agree
            agree = 2 if (parts["technical"] * sign > 0 and parts["option_chain"] * sign > 0) else 1
        else:
            # a futures OI change under a third of the full size is noise, not agreement
            votes = {**parts, "futures_oi": parts["futures_oi"] if oi_strength(fut.get("oi_chg_pct")) >= 1 / 3 else 0}
            agree = sum(1 for k in ("technical", "futures_oi", "option_chain") if votes[k] * sign > 0)
        if agree < 2:
            confidence -= 15; res["flags"].append("signals disagree")
        res.update({"total": total, "direction": direction, "confidence": max(0, min(100, int(confidence))),
                    "agree": agree})

        # strike selection
        res["strike"] = self.choose_strike(sym, info, ch, direction, expiry) if expiry and spot else None
        return res

    def choose_strike(self, sym: str, info: Dict[str, Any], ch: Dict[str, Any], side: str, expiry: str) -> Optional[Dict[str, Any]]:
        lot = int(info.get("lot") or 0)
        spot = ch["spot"]
        leg = "ce" if side == "CE" else "pe"
        otm = [s for s in ch["strikes"] if (s["k"] > spot if side == "CE" else s["k"] < spot)]
        otm.sort(key=lambda s: abs(s["k"] - spot))
        good = [s for s in otm if s[leg]["ltp"] and s[leg]["ltp"] > 0.5 and s[leg]["oi"] > 0 and (s[leg]["vol"] or 0) > 0]

        def first_within(budget):
            return next((s for s in good if s[leg]["ltp"] * lot <= budget), None)

        near, cheap = first_within(STRETCH_BUDGET), first_within(BUDGET)
        best = near or cheap
        if not best:
            untraded = sum(1 for s in otm if s[leg]["ltp"] and not s[leg]["vol"])
            return {"error": f"no liquid OTM {side} within Rs {int(STRETCH_BUDGET)} a lot"
                             + (f" ({untraded} left out: no trading volume today)" if untraded else "")}
        rows = {(round(r["strike"], 2), r["opt_type"]): r for r in info["rows"] if r.get("expiry") == expiry}

        def card(s):
            r = rows.get((round(s["k"], 2), side)) or {}
            prem = s[leg]["ltp"]
            return {"strike": s["k"], "type": side, "premium": prem, "lot_cost": round(prem * lot), "oi": s[leg]["oi"],
                    "volume": s[leg]["vol"], "iv": s[leg]["iv"], "otm_pct": round(100 * abs(s["k"] - spot) / spot, 2),
                    "scrip_code": r.get("scrip_code"), "instrument": r.get("trading_symbol") or f"{sym} {s['k']:g} {side}",
                    "custom": f"{sym} {datetime.date.fromisoformat(expiry).strftime('%d %b').upper()} {s['k']:g} {side}"}
        out = {"pick": card(best), "expiry": expiry, "lot": lot}
        if cheap and near and cheap["k"] != near["k"]:
            out["within_2000"] = card(cheap)
        return out

    def daily_oi(self, today: datetime.date) -> List[Dict[str, Any]]:
        """Today's closing OI of every BTST stock, for oi_history.save()."""
        con = self._contracts_cache = self.contracts()
        self.futures_misses = 0
        self._broker_futures = None
        self._day_chg = {}      # the 10:30 price change is stale now: use the futures' own full-day change
        out = []
        for sym in UNIVERSE:
            info = con.get(sym)
            expiry = self.pick_expiry(info["rows"], today) if info else None
            if not expiry or int(info.get("lot") or 10 ** 9) > MAX_LOT:
                continue
            try:
                nse = self.chain(sym, expiry)
                broker = nse if nse.get("source") == "broker" else self.chain_from_broker(sym, expiry)
                out.append(oi_history.item(sym, today, expiry, self.futures(sym), broker,
                                           nse if nse.get("source") == "NSE" else {}, self.broker_futures_oi(sym)))
            except Exception as exc:
                logger.warning("Daily OI of %s skipped: %s", sym, type(exc).__name__)
            time.sleep(0.3)
        return out

    # ---- run -------------------------------------------------------------------------------------------
    def run(self) -> Dict[str, Any]:
        t0 = time.time()
        today = datetime.datetime.now(IST).date()
        if callable(getattr(self, "pre_run", None)):
            self.pre_run()
        con = self.contracts()
        self._contracts_cache = con
        uni = []
        for sym in UNIVERSE:
            info = con.get(sym)
            if not info:
                continue
            if int(info.get("lot") or 10 ** 9) > MAX_LOT:
                continue
            uni.append((sym, info))
        ctx = self.market_context()
        ev = self.events()
        self._spurts = self.oi_spurts()
        self.futures_misses = 0
        self._broker_futures = None
        rows = []
        for sym, info in uni:
            try:
                rows.append(self.analyse(sym, info, ctx, ev, today))
            except Exception as exc:
                logger.exception("BTST analyse %s failed", sym)
                rows.append({"symbol": sym, "error": f"{type(exc).__name__}: {exc}", "confidence": 0})
            time.sleep(0.3)
        rows.sort(key=lambda r: -r.get("confidence", 0))
        return {"at": datetime.datetime.now(IST).strftime("%d %b %H:%M:%S"), "seconds": round(time.time() - t0, 1),
                "diag": {**self.diag, "nse_errors": dict(self.nse.errors)},
                "data": data_report(rows, ctx, self.events_ok),
                "context": {k: ctx.get(k) for k in ("regime", "cti", "vix")}, "stocks": rows,
                "universe": [s for s, _ in uni], "rules": {"budget": BUDGET, "stretch_budget": STRETCH_BUDGET,
                "stop_pct": 50, "target_pct": 100, "max_days": 7, "short_expiry_days": SHORT_EXPIRY_DAYS,
                "no_call_days_before_expiry": NO_CALL_DAYS}}

    def refresh(self, wait: bool = False) -> Dict[str, Any]:
        def work():
            try:
                res = self.run()
                with self._lock:
                    self.state = {"status": "done", **res}
            except Exception as exc:
                logger.exception("BTST run failed")
                with self._lock:
                    self.state = {**self.state, "status": "failed", "error": str(exc)}
        with self._lock:
            if self.state.get("status") == "running":
                return self.state
            prev = dict(self.state)
            self.state = {**prev, "status": "running", "started": time.time()}
        if wait:
            work()
        else:
            threading.Thread(target=work, daemon=True, name="btst-run").start()
        return self.state


def data_report(rows: List[Dict[str, Any]], ctx: Dict[str, Any], events_ok: bool) -> Dict[str, Any]:
    """Where each input came from and what was missing, so a day without data is not taken for a quiet market."""
    rows = [r for r in rows if "chain" in r]
    names = {"broker": "INDstocks", None: "missing"}
    stocks = [r for r in rows if r["symbol"] not in INDEX_SYMBOLS]

    def count(values):
        out: Dict[str, int] = {}
        for v in values:
            out[names.get(v, v)] = out.get(names.get(v, v), 0) + 1
        return out
    src = {"futures OI": count((r.get("futures") or {}).get("source") for r in stocks),
           "option data": count(r["chain"].get("source") for r in rows),
           "sector move": count(ctx.get("sector_source") if r["sector"]["chg_pct"] is not None else None for r in rows),
           "results dates": count(r.get("results_status") or "unknown" for r in stocks)}
    missing = ([] if ctx.get("regime") else ["market trend"]) + ([] if events_ok else ["results calendar"])
    for name, total in (("futures OI", len(stocks)), ("option data", len(rows)), ("sector move", len(rows))):
        if src[name].get("missing"):
            missing.append(f"{name} for {src[name]['missing']} of {total} stocks")
    if any(r.get("futures_unscored") for r in stocks):
        missing.append("futures OI from INDstocks not scored (unreliable in the days before expiry)")
    return {"sources": src, "missing": missing}


def journal_pick(r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if r.get("no_call"):
        return None
    st = (r.get("strike") or {}).get("pick")
    if not st or not st.get("scrip_code") or not st.get("premium"):
        return None
    prem = float(st["premium"])
    oi_notes = r.get("oi_notes") or []
    if r.get("backup"):
        oi_notes = oi_notes + ["INDstocks used for " + ", ".join(r["backup"])]
    why = "; ".join(([r["results_date"]] if r.get("results_date") else []) + oi_notes + [n for n in r.get("notes") or [] if n not in oi_notes][:4])
    return {"source": "scanner", "market": "NSE_BTST", "symbol": f"{r['symbol']} {st['type']}", "direction": "LONG",
            "entry": round(prem, 2), "stop_loss": round(prem * 0.5, 2), "target": round(prem * 2.0, 2),
            "scrip_code": st["scrip_code"], "instrument": st["custom"], "lot_size": r.get("lot"),
            "score": float(r.get("confidence") or 0),
            "expiry": r.get("expiry"), "exit_by": r.get("exit_by"),
            "reason": (f"BTST {st['type']} | " + (f"EXPIRES IN {r['days_to_expiry']} DAYS, exit by {r['exit_by']} | "
                       if (r.get("days_to_expiry") or 99) < SHORT_EXPIRY_DAYS else "") + why)[:300]}
