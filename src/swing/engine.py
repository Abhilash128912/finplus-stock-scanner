"""
FinPlus SWING (cash delivery, long only) - one suggestion a day.

Universe: the scanner's quality cash list (~330 stocks, price >= Rs 50, turnover >= Rs 15 Cr).
Daily bars from the INDstocks broker (once a day, ~300 days); today's bar is rebuilt from live quotes on
every hourly scan, so setups are judged on the day as it stands.

Setups (daily chart):
  BREAKOUT   close above the highest high of the previous 20 days, today's volume pace >= 1.5x the
             20-day average, close above a rising EMA50, RSI14 55-75, not more than 8 % above EMA20
  PULLBACK   uptrend (close > EMA50, EMA20 > EMA50, EMA50 rising); one of the last 3 days dipped to EMA20;
             today green and above yesterday's high; RSI14 45-65
Stop: lowest low of the last 5 days - 0.25 ATR, kept between 1 and 2.5 ATR below the entry.
Target 2R. Exit after 10 trading days if neither is hit. Quantity = Rs 10,000 / price.
Score 60 + volume pace (up to +10) + strength vs Nifty over 20 days (+/-10) + close near the day's high (+5)
+ market trend (Nifty above/below its EMA50: +10/-15). One pick a day (15:15) - the best with score >= 70.
"""
from __future__ import annotations

import datetime
import logging
import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import requests

logger = logging.getLogger("swing")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
INDSTOCKS = "https://api.indstocks.com"
NIFTY = "NIDX_40000001"
CAPITAL = 10000.0
REWARD_R = 2.0
MAX_HOLD_DAYS = 10
MIN_SCORE = 70


def _ema(v: List[float], n: int) -> List[float]:
    k, e, out = 2.0 / (n + 1), v[0], []
    for x in v:
        e = x * k + e * (1 - k)
        out.append(e)
    return out


def _rsi(c: List[float], n: int = 14) -> Optional[float]:
    if len(c) < n + 1:
        return None
    g = l = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]
        g += max(d, 0); l += max(-d, 0)
    ag, al = g / n, l / n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def fetch_daily(headers: Dict[str, str], code: str, days: int = 300) -> List[Dict[str, Any]]:
    end = int(time.time() * 1000)
    out: Dict[int, Dict[str, Any]] = {}
    for chunk in range(0, days, 200):
        e = end - chunk * 86400 * 1000
        try:
            r = requests.get(INDSTOCKS + "/market/historical/1day", headers=headers, timeout=15,
                             params={"scrip-codes": code, "start_time": e - 200 * 86400 * 1000, "end_time": e})
            if r.status_code == 200:
                for c in ((r.json().get("data") or {}).get(code) or {}).get("candles") or []:
                    ts = int(float(c["ts"]))
                    ts = ts // 1000 if ts > 10_000_000_000 else ts
                    out[ts] = {"t": ts, "o": float(c["o"]), "h": float(c["h"]), "l": float(c["l"]),
                               "c": float(c["c"]), "v": float(c.get("v") or 0)}
        except Exception as exc:
            logger.info("daily %s failed: %s", code, type(exc).__name__)
        time.sleep(0.25)
    bars = [out[k] for k in sorted(out)]
    for b in bars:
        b["d"] = datetime.datetime.fromtimestamp(b["t"], IST).date()
    return bars


def evaluate(bars: List[Dict[str, Any]], i: int, nifty_ret20: Optional[float], nifty_up: Optional[bool],
             vol_pace: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Setup check on bar i (bars[:i] are complete days; bars[i] is today, possibly partial)."""
    if i < 60:
        return None
    cl = [b["c"] for b in bars[:i + 1]]
    b, p = bars[i], bars[i - 1]
    e20, e50 = _ema(cl, 20), _ema(cl, 50)
    rsi = _rsi(cl[-80:])
    tr = [max(x["h"] - x["l"], abs(x["h"] - y["c"]), abs(x["l"] - y["c"])) for y, x in zip(bars[i - 14:i], bars[i - 13:i + 1])]
    atr = sum(tr) / len(tr)
    if atr <= 0 or rsi is None:
        return None
    vavg = sum(x["v"] for x in bars[i - 20:i]) / 20.0
    pace = vol_pace if vol_pace is not None else (b["v"] / vavg if vavg else 0)
    rising = e50[-1] > e50[-11]
    setup = None
    hh20 = max(x["h"] for x in bars[i - 20:i])
    if b["c"] > hh20 and pace >= 1.5 and b["c"] > e50[-1] and rising and 55 <= rsi <= 75 and b["c"] <= e20[-1] * 1.08:
        setup = "BREAKOUT"
    elif (b["c"] > e50[-1] and e20[-1] > e50[-1] and rising and 45 <= rsi <= 65 and b["c"] > b["o"] and b["c"] > p["h"]
          and any(bars[j]["l"] <= e20[j - i - 1] * 1.01 for j in range(i - 3, i))):
        setup = "PULLBACK"
    if not setup:
        return None
    entry = b["c"]
    stop = min(x["l"] for x in bars[i - 4:i + 1]) - 0.25 * atr
    risk = entry - stop
    if risk < atr:
        stop, risk = entry - atr, atr
    if risk > 2.5 * atr:
        return None
    score = 60
    score += min(10, max(0, int((pace - 1.0) * 10)))
    ret20 = 100 * (b["c"] / bars[i - 20]["c"] - 1)
    if nifty_ret20 is not None:
        rel = ret20 - nifty_ret20
        score += 10 if rel >= 5 else (5 if rel >= 2 else (-10 if rel < 0 else 0))
    pos = (b["c"] - b["l"]) / ((b["h"] - b["l"]) or 1)
    score += 5 if pos >= 0.7 else 0
    if nifty_up is not None:
        score += 10 if nifty_up else -15
    return {"setup": setup, "entry": round(entry, 2), "stop": round(stop, 2), "target": round(entry + REWARD_R * risk, 2),
            "risk_pct": round(100 * risk / entry, 2), "rsi": round(rsi, 1), "vol_pace": round(pace, 2),
            "ret20": round(ret20, 2), "score": int(score), "atr_pct": round(100 * atr / entry, 2)}


class SwingEngine:
    def __init__(self, auth_headers: Callable[[], Optional[Dict[str, str]]], universe: Callable[[], List[str]],
                 resolve: Callable[[str], Optional[str]], quotes: Callable[[List[str]], Dict[str, Dict[str, Any]]]):
        self.auth_headers, self.universe, self.resolve, self.quotes = auth_headers, universe, resolve, quotes
        self.daily: Dict[str, List[Dict[str, Any]]] = {}
        self.daily_day: Optional[datetime.date] = None
        self.nifty: List[Dict[str, Any]] = []
        self.state: Dict[str, Any] = {"status": "idle"}
        self._lock = threading.Lock()

    def load_daily(self, force: bool = False) -> None:
        today = datetime.datetime.now(IST).date()
        if self.daily and self.daily_day == today and not force:
            return
        h = self.auth_headers()
        if not h:
            return
        data = {}
        for sym in self.universe():
            code = self.resolve(sym)
            if not code:
                continue
            bars = [b for b in fetch_daily(h, code) if b["d"] < today]  # completed days only
            if len(bars) > 80:
                data[sym] = bars
        self.nifty = [b for b in fetch_daily(h, NIFTY) if b["d"] < today]
        self.daily, self.daily_day = data, today

    def scan(self) -> Dict[str, Any]:
        t0 = time.time()
        self.load_daily()
        now = datetime.datetime.now(IST)
        open_min = 9 * 60 + 15
        frac = min(1.0, max(0.05, (now.hour * 60 + now.minute - open_min) / 375.0))
        q = self.quotes(list(self.daily.keys()))
        nifty_up = nifty_ret = None
        if len(self.nifty) > 60:
            nc = [b["c"] for b in self.nifty]
            nifty_up = nc[-1] > _ema(nc, 50)[-1]
            nifty_ret = 100 * (nc[-1] / nc[-21] - 1)
        cands = []
        for sym, bars in self.daily.items():
            qt = q.get(sym) or {}
            ltp = qt.get("ltp")
            if not ltp:
                continue
            today = {"t": int(now.timestamp()), "d": now.date(), "o": qt.get("day_open") or ltp, "h": qt.get("day_high") or ltp,
                     "l": qt.get("day_low") or ltp, "c": float(ltp), "v": float(qt.get("volume") or 0)}
            seq = bars + [today]
            vavg = sum(x["v"] for x in bars[-20:]) / 20.0
            pace = (today["v"] / frac) / vavg if vavg else 0
            r = evaluate(seq, len(seq) - 1, nifty_ret, nifty_up, pace)
            if r:
                qty = int(CAPITAL // r["entry"])
                if qty < 1:
                    continue
                r.update({"symbol": sym, "qty": qty, "value": round(qty * r["entry"]), "scrip_code": self.resolve(sym),
                          "day_chg_pct": qt.get("change_pct")})
                cands.append(r)
        cands.sort(key=lambda r: -r["score"])
        return {"at": now.strftime("%d %b %H:%M"), "seconds": round(time.time() - t0, 1), "stocks": len(self.daily),
                "nifty_above_ema50": nifty_up, "nifty_ret20": round(nifty_ret, 2) if nifty_ret is not None else None,
                "candidates": cands[:25], "rules": {"capital": CAPITAL, "reward_r": REWARD_R, "max_hold_days": MAX_HOLD_DAYS,
                                                    "min_score": MIN_SCORE}}

    def refresh(self, wait: bool = False) -> Dict[str, Any]:
        def work():
            try:
                res = self.scan()
                with self._lock:
                    self.state = {"status": "done", **res}
            except Exception as exc:
                logger.exception("Swing scan failed")
                with self._lock:
                    self.state = {**self.state, "status": "failed", "error": str(exc)}
        with self._lock:
            if self.state.get("status") == "running":
                return self.state
            self.state = {**self.state, "status": "running"}
        if wait:
            work()
        else:
            threading.Thread(target=work, daemon=True, name="swing-scan").start()
        return self.state


def journal_pick(r: Dict[str, Any]) -> Dict[str, Any]:
    return {"source": "scanner", "market": "NSE_SWING", "symbol": r["symbol"], "direction": "LONG",
            "entry": r["entry"], "stop_loss": r["stop"], "target": r["target"], "scrip_code": r["scrip_code"],
            "instrument": f"{r['symbol']} (delivery, qty {r['qty']})", "lot_size": r["qty"], "score": float(r["score"]),
            "reason": (f"SWING {r['setup']} | RSI {r['rsi']}, volume pace {r['vol_pace']}x, 20-day {r['ret20']:+.1f}%, "
                       f"risk {r['risk_pct']}%; hold up to {MAX_HOLD_DAYS} trading days")[:300]}


# --------------------------------------------------------------------------------------------- backtest
BT: Dict[str, Any] = {"status": "idle"}
DELIVERY_COST_PCT = 0.25  # STT 0.1% each side + exchange/stamp/GST/DP on Rs 10,000 round trip ~0.25 %


def backtest(engine: SwingEngine) -> None:
    BT.clear()
    BT.update({"status": "running", "started": time.time()})
    try:
        engine.load_daily()
        data, nifty = engine.daily, engine.nifty
        nd = {b["d"]: i for i, b in enumerate(nifty)}
        nc = [b["c"] for b in nifty]
        ne50 = _ema(nc, 50) if nc else []
        by_day: Dict[datetime.date, List] = {}
        for sym, bars in data.items():
            for i in range(60, len(bars) - 1):
                d = bars[i]["d"]
                ni = nd.get(d)
                up = (nc[ni] > ne50[ni]) if ni is not None else None
                ret = (100 * (nc[ni] / nc[ni - 20] - 1)) if ni is not None and ni >= 20 else None
                r = evaluate(bars, i, ret, up)
                if r and int(CAPITAL // r["entry"]) >= 1:
                    by_day.setdefault(d, []).append((r["score"], sym, i, r))
        variants = {}
        for name, min_score, per_day, skip_down in (("1 pick a day, score >= 70", 70, 1, False),
                                                    ("1 pick a day, score >= 70, only when Nifty above EMA50", 70, 1, True),
                                                    ("1 pick a day, any score", 0, 1, False),
                                                    ("up to 3 a day, score >= 70", 70, 3, False)):
            trades, busy = [], {}
            for d in sorted(by_day):
                taken = 0
                for sc, sym, i, r in sorted(by_day[d], key=lambda x: -x[0]):
                    if taken >= per_day or sc < min_score or busy.get(sym, -1) >= i:
                        continue
                    ni = nd.get(d)
                    if skip_down and ni is not None and nc[ni] <= ne50[ni]:
                        continue
                    bars = data[sym]
                    entry, stop, tgt = r["entry"], r["stop"], r["target"]
                    out = None
                    for j in range(i + 1, min(i + 1 + MAX_HOLD_DAYS, len(bars))):
                        bj = bars[j]
                        if bj["o"] <= stop:
                            out = (bj["o"], "STOP (gap)", j)
                        elif bj["l"] <= stop:
                            out = (stop, "STOP", j)
                        elif bj["h"] >= tgt:
                            out = (max(tgt, bj["o"]), "TARGET 2R", j)
                        elif j == i + MAX_HOLD_DAYS or j == len(bars) - 1:
                            out = (bj["c"], "TIME (10 days)", j)
                        if out:
                            break
                    if not out:
                        continue
                    qty = int(CAPITAL // entry)
                    pnl = (out[0] - entry) * qty - CAPITAL * DELIVERY_COST_PCT / 100
                    trades.append({"symbol": sym, "date": d.isoformat(), "setup": r["setup"], "score": sc, "entry": entry,
                                   "exit": round(out[0], 2), "why": out[1], "days": out[2] - i, "pnl": round(pnl),
                                   "r": round((out[0] - entry) / (entry - stop), 2)})
                    busy[sym] = out[2]
                    taken += 1
            n = len(trades)
            variants[name] = {"trades": n, "win_pct": round(100 * sum(t["pnl"] > 0 for t in trades) / n, 1) if n else None,
                              "target_pct": round(100 * sum(t["why"].startswith("TARGET") for t in trades) / n, 1) if n else None,
                              "avg_r": round(sum(t["r"] for t in trades) / n, 2) if n else None,
                              "net_rs": sum(t["pnl"] for t in trades), "avg_rs": round(sum(t["pnl"] for t in trades) / n) if n else None,
                              "breakout": sum(t["setup"] == "BREAKOUT" for t in trades), "pullback": sum(t["setup"] == "PULLBACK" for t in trades),
                              "last": trades[-8:]}
        first = min((b[0]["d"] for b in data.values()), default=None)
        BT.update({"status": "done", "stocks": len(data), "from": first.isoformat() if first else None, "variants": variants,
                   "seconds": round(time.time() - BT["started"])})
    except Exception as exc:
        logger.exception("Swing backtest failed")
        BT.update({"status": "failed", "error": repr(exc)})
