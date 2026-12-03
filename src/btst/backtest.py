"""
BTST backtest (technical part only - futures OI, option-chain, news and breadth have no usable history).

For each of the BTST stocks, on ~1 year of daily candles:
  signal  the engine's daily technical score (EMA20/50 trend, close vs yesterday's high/low, where the day
          closed in its range, RSI14) - CE when positive, PE when negative, if |score| >= threshold
  option  bought at the day's close: the nearest OTM strike (real strike step) whose one lot costs <= Rs 3,000,
          nearest monthly expiry (last Tuesday; Thursday before Sep 2025), no trade in the last 3 days
          before expiry. Priced with Black-Scholes, volatility = 20-day realised volatility x 1.15.
  exit    target +100 %, stop -50 % (checked with each day's high/low; stop first if both), day 7 close,
          or 3 days before expiry. Rs 80 charges per round trip. At most 3 new trades a day (strongest).
Option prices are estimates (no option price history is available), so treat results as direction quality.
"""
from __future__ import annotations

import calendar
import datetime
import logging
import math
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from src.btst.engine import BUDGET, STRETCH_BUDGET, INDSTOCKS, IST, MAX_LOT, UNIVERSE, _ema, _rsi

logger = logging.getLogger("btst.backtest")
STATE: Dict[str, Any] = {"status": "idle"}
CHARGES = 80.0
THRESHOLDS = (10, 15, 20)
NIFTY = "NIDX_40000001"


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(spot: float, k: float, t_years: float, vol: float, call: bool, r: float = 0.065) -> float:
    if t_years <= 0 or vol <= 0:
        return max(0.0, (spot - k) if call else (k - spot))
    d1 = (math.log(spot / k) + (r + vol * vol / 2) * t_years) / (vol * math.sqrt(t_years))
    d2 = d1 - vol * math.sqrt(t_years)
    if call:
        return spot * _ncdf(d1) - k * math.exp(-r * t_years) * _ncdf(d2)
    return k * math.exp(-r * t_years) * _ncdf(-d2) - spot * _ncdf(-d1)


def monthly_expiry(d: datetime.date) -> datetime.date:
    """Last Tuesday of the month (NSE from Sep 2025), last Thursday before that; rolls to next month if passed."""
    for add in (0, 1):
        y, m = d.year + (d.month + add - 1) // 12, (d.month + add - 1) % 12 + 1
        last = datetime.date(y, m, calendar.monthrange(y, m)[1])
        wd = 1 if datetime.date(y, m, 1) >= datetime.date(2025, 9, 1) else 3
        e = last - datetime.timedelta(days=(last.weekday() - wd) % 7)
        if e >= d:
            return e
    return d


def strike_step(price: float, sym: str = "") -> float:
    if sym == "MIDCPNIFTY":
        return 25.0
    for lim, st in ((250, 2.5), (500, 5), (1000, 10), (2500, 20), (5000, 50), (10000, 100), (1e12, 250)):
        if price <= lim:
            return st
    return 100


def tech_score(bars: List[Dict[str, Any]], i: int) -> Optional[int]:
    if i < 60:
        return None
    closes = [b["c"] for b in bars[:i + 1]]
    e20, e50 = _ema(closes, 20)[-1], _ema(closes, 50)[-1]
    c, prev = bars[i], bars[i - 1]
    s = 0
    if c["c"] > e20 > e50:
        s += 10
    elif c["c"] < e20 < e50:
        s -= 10
    else:
        s += 4 if c["c"] > e20 else -4
    if c["c"] > prev["h"]:
        s += 7
    elif c["c"] < prev["l"]:
        s -= 7
    pos = (c["c"] - c["l"]) / ((c["h"] - c["l"]) or 1)
    s += 5 if pos >= 0.75 else (-5 if pos <= 0.25 else 0)
    r = _rsi(closes[-60:])
    if r is not None:
        s += 5 if 55 <= r <= 72 else (-5 if 28 <= r <= 45 else 0)
    return s


def hvol(bars: List[Dict[str, Any]], i: int) -> float:
    rets = [math.log(bars[j]["c"] / bars[j - 1]["c"]) for j in range(i - 19, i + 1)]
    m = sum(rets) / len(rets)
    return math.sqrt(sum((x - m) ** 2 for x in rets) / (len(rets) - 1)) * math.sqrt(252)


def fetch_daily(headers: Dict[str, str], code: str, days: int = 420) -> List[Dict[str, Any]]:
    end = int(time.time() * 1000)
    out: Dict[int, Dict[str, Any]] = {}
    for chunk in range(0, days, 200):  # in 200-day windows
        e = end - chunk * 86400 * 1000
        s = e - 200 * 86400 * 1000
        try:
            r = requests.get(INDSTOCKS + "/market/historical/1day", headers=headers, timeout=15,
                             params={"scrip-codes": code, "start_time": s, "end_time": e})
            if r.status_code == 200:
                for c in ((r.json().get("data") or {}).get(code) or {}).get("candles") or []:
                    ts = int(float(c.get("ts")))
                    out[ts] = {"t": ts, "o": float(c["o"]), "h": float(c["h"]), "l": float(c["l"]), "c": float(c["c"])}
        except Exception as exc:
            logger.info("daily %s failed: %s", code, type(exc).__name__)
        time.sleep(0.3)
    return [out[k] for k in sorted(out)]


def simulate(sym: str, bars: List[Dict[str, Any]], lot: int, i: int, call: bool, budget: float,
             stop_mode: str = "intraday", target_x: float = 2.0, strike_mode: str = "budget") -> Optional[Dict[str, Any]]:
    d0 = datetime.datetime.fromtimestamp(bars[i]["t"], IST).date()
    exp = monthly_expiry(d0)
    if (exp - d0).days <= 3:
        return None
    spot, vol = bars[i]["c"], hvol(bars, i) * 1.15
    step = strike_step(spot)
    t0 = (exp - d0).days / 365.0
    k = (math.floor(spot / step) + 1) * step if call else (math.ceil(spot / step) - 1) * step
    prem = None
    if strike_mode == "atm":
        k = round(spot / step) * step
        prem = bs(spot, k, t0, vol, call)
    elif strike_mode == "otm1":
        prem = bs(spot, k, t0, vol, call)
    else:
        for _ in range(60):
            p = bs(spot, k, t0, vol, call)
            if p * lot <= budget and p >= 0.5:
                prem = p
                break
            k = k + step if call else k - step
    if not prem or prem < 0.5:
        return None
    exit_by = exp - datetime.timedelta(days=3)
    for j in range(i + 1, min(i + 8, len(bars))):
        dj = datetime.datetime.fromtimestamp(bars[j]["t"], IST).date()
        tj = max((exp - dj).days, 0) / 365.0
        best = bs(bars[j]["h"] if call else bars[j]["l"], k, tj, vol, call)
        worst = bs(bars[j]["l"] if call else bars[j]["h"], k, tj, vol, call)
        close_val = bs(bars[j]["c"], k, tj, vol, call)
        if stop_mode == "trail":  # stop = half of the best value reached so far (starts at -50% of entry)
            level = max(prem, peak) * 0.5
            if worst <= level:
                px, why = level, ("STOP -50%" if peak <= prem else "TRAIL (half of peak)")
                pnl = (px - prem) * lot - CHARGES
                return {"symbol": sym, "date": entry_date.isoformat(), "type": "CE" if call else "PE", "strike": k,
                        "spot": round(spot, 2), "otm_pct": round(100 * abs(k - spot) / spot, 2), "premium": round(prem, 2),
                        "cost": round(prem * lot), "exit": round(px, 2), "days": n, "why": why, "pnl": round(pnl), "win": pnl > 0}
            peak = max(peak, best)
        if stop_mode == "intraday" and worst <= prem * 0.5:
            px, why = prem * 0.5, "STOP -50%"
        elif best >= prem * target_x:
            px, why = prem * target_x, f"TARGET +{int(round((target_x - 1) * 100))}%"
        elif stop_mode == "close" and close_val <= prem * 0.5:
            px, why = close_val, "STOP -50% (at close)"
        elif dj >= exit_by or j == i + 7 or j == len(bars) - 1:
            px, why = bs(bars[j]["c"], k, tj, vol, call), ("EXPIRY -3D" if dj >= exit_by else "DAY 7")
        else:
            continue
        pnl = (px - prem) * lot - CHARGES
        return {"symbol": sym, "date": d0.isoformat(), "type": "CE" if call else "PE", "strike": k, "spot": round(spot, 2),
                "otm_pct": round(100 * abs(k - spot) / spot, 2), "premium": round(prem, 2), "cost": round(prem * lot),
                "exit": round(px, 2), "days": j - i, "why": why, "pnl": round(pnl), "win": pnl > 0}
    return None


def stats(tr: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not tr:
        return {"trades": 0}
    n = len(tr)
    return {"trades": n, "win_pct": round(100 * sum(t["win"] for t in tr) / n, 1),
            "target_pct": round(100 * sum(t["why"].startswith("TARGET") for t in tr) / n, 1),
            "stop_pct": round(100 * sum(t["why"].startswith("STOP") for t in tr) / n, 1),
            "net_rs": sum(t["pnl"] for t in tr), "avg_rs": round(sum(t["pnl"] for t in tr) / n),
            "avg_cost": round(sum(t["cost"] for t in tr) / n)}


def run(engine) -> None:
    STATE.clear()
    STATE.update({"status": "running", "started": time.time(), "progress": ""})
    try:
        headers = engine.auth_headers()
        con = engine.contracts()
        data = {}
        for sym in UNIVERSE:
            info = con.get(sym)
            code = engine.resolve_equity(sym)
            if not info or not code or int(info.get("lot") or 1e9) > MAX_LOT:
                continue
            STATE["progress"] = f"loading {sym}"
            bars = fetch_daily(headers, code)
            if len(bars) > 80:
                data[sym] = (bars, int(info["lot"]))
        nifty = fetch_daily(headers, NIFTY)
        n_trend = {}
        if len(nifty) > 60:
            closes = [b["c"] for b in nifty]
            e50 = _ema(closes, 50)
            for b, e in zip(nifty, e50):
                n_trend[datetime.datetime.fromtimestamp(b["t"], IST).date()] = 1 if b["c"] > e else -1
        STATE["progress"] = "simulating"
        STATE["data_cache"] = None
        # candidate signals per day
        by_day: Dict[datetime.date, List] = {}
        for sym, (bars, lot) in data.items():
            for i in range(60, len(bars) - 1):
                sc = tech_score(bars, i)
                if sc:
                    by_day.setdefault(datetime.datetime.fromtimestamp(bars[i]["t"], IST).date(), []).append((abs(sc), sc, sym, i))
        results = {}
        for thr in THRESHOLDS:
            for filt in ("all", "with_nifty_trend"):
                for budget_name, budget in (("rs3000", STRETCH_BUDGET), ("rs2000", BUDGET)):
                    busy: Dict[str, int] = {}
                    trades = []
                    for d in sorted(by_day):
                        cands = sorted((c for c in by_day[d] if c[0] >= thr), reverse=True)
                        taken = 0
                        for _, sc, sym, i in cands:
                            if taken >= 3 or busy.get(sym, -1) >= i:
                                continue
                            if filt == "with_nifty_trend" and n_trend.get(d, 0) * sc <= 0:
                                continue
                            bars, lot = data[sym]
                            t = simulate(sym, bars, lot, i, sc > 0, budget)
                            if t:
                                trades.append(t)
                                busy[sym] = i + t["days"]
                                taken += 1
                    key = f"score>={thr} | {filt} | {budget_name}"
                    results[key] = {"all": stats(trades), "CE": stats([t for t in trades if t["type"] == "CE"]),
                                    "PE": stats([t for t in trades if t["type"] == "PE"]),
                                    "by_stock": {s: stats([t for t in trades if t["symbol"] == s]) for s in data}}
                    if thr == 15 and filt == "all" and budget_name == "rs3000":
                        STATE["sample_trades"] = trades[-25:]
        variants = {}
        for vname, mode, tx, sm in (("stop -50% intraday, target +100% (current rules)", "intraday", 2.0, "budget"),
                                    ("stop -50% only on a closing basis, target +100%", "close", 2.0, "budget"),
                                    ("no stop, target +100%, exit day 7", "none", 2.0, "budget"),
                                    ("stop -50% at close, target +50%", "close", 1.5, "budget"),
                                    ("1 strike OTM (any cost), current rules", "intraday", 2.0, "otm1"),
                                    ("1 strike OTM (any cost), stop at close, target +50%", "close", 1.5, "otm1"),
                                    ("ATM (any cost), current rules", "intraday", 2.0, "atm"),
                                    ("ATM (any cost), stop at close, target +50%", "close", 1.5, "atm")):
            busy, trades = {}, []
            for d in sorted(by_day):
                taken = 0
                for _, sc, sym, i in sorted((c for c in by_day[d] if c[0] >= 15), reverse=True):
                    if taken >= 3 or busy.get(sym, -1) >= i:
                        continue
                    bars, lot = data[sym]
                    t = simulate(sym, bars, lot, i, sc > 0, STRETCH_BUDGET, mode, tx, sm)
                    if t:
                        trades.append(t); busy[sym] = i + t["days"]; taken += 1
            variants[vname] = {"all": stats(trades), "CE": stats([t for t in trades if t["type"] == "CE"]),
                               "PE": stats([t for t in trades if t["type"] == "PE"])}
        STATE["exit_variants"] = variants
        first = min((b[0][0]["t"] for b in data.values()), default=None)
        STATE.update({"status": "done", "stocks": len(data), "nifty_days": len(nifty), "results": results,
                      "from": datetime.datetime.fromtimestamp(first, IST).date().isoformat() if first else None,
                      "seconds": round(time.time() - STATE["started"])})
    except Exception as exc:
        logger.exception("BTST backtest failed")
        STATE.update({"status": "failed", "error": repr(exc)})


def start(engine) -> bool:
    if STATE.get("status") == "running":
        return False
    threading.Thread(target=run, args=(engine,), daemon=True, name="btst-backtest").start()
    return True


# ------------------------------------------------------------------------------------------------------------
# Entry-time study: buy at 10:30 AM (signal from the first hour) vs at the close (15:10-15:30), same 15m data.
# ------------------------------------------------------------------------------------------------------------
INTRA: Dict[str, Any] = {"status": "idle"}
INTRA_DATA: Dict[str, Any] = {}


def fetch_15m(headers: Dict[str, str], code: str, max_days: int = 370) -> List[Dict[str, Any]]:
    """15m bars going back as far as the broker allows (7-day windows), oldest first. ts = UTC epoch seconds."""
    out: Dict[int, Dict[str, Any]] = {}
    end = int(time.time() * 1000)
    empty = 0
    for w in range(0, max_days, 7):
        e = end - w * 86400 * 1000
        s = e - 7 * 86400 * 1000
        got = 0
        try:
            r = requests.get(INDSTOCKS + "/market/historical/15minute", headers=headers, timeout=15,
                             params={"scrip-codes": code, "start_time": s, "end_time": e})
            if r.status_code == 200:
                for c in ((r.json().get("data") or {}).get(code) or {}).get("candles") or []:
                    ts = int(float(c["ts"]))
                    ts = ts // 1000 if ts > 10_000_000_000 else ts
                    if ts % 900:
                        continue
                    out[ts] = {"t": ts, "o": float(c["o"]), "h": float(c["h"]), "l": float(c["l"]), "c": float(c["c"])}
                    got += 1
        except Exception as exc:
            logger.info("15m %s failed: %s", code, type(exc).__name__)
        empty = empty + 1 if got == 0 else 0
        if empty >= 3:  # three empty weeks in a row: history ends here
            break
        time.sleep(0.3)
    return [out[k] for k in sorted(out)]


def _days_from_15m(bars15: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """[{date, o,h,l,c, bars:[15m...]}] per IST trading day."""
    days: Dict[datetime.date, Dict[str, Any]] = {}
    for b in bars15:
        dt = datetime.datetime.fromtimestamp(b["t"], IST)
        d = days.setdefault(dt.date(), {"date": dt.date(), "bars": []})
        d["bars"].append({**b, "hm": dt.strftime("%H:%M")})
    out = []
    for d in sorted(days):
        bs_ = days[d]["bars"]
        if len(bs_) < 20:
            continue
        out.append({"date": d, "o": bs_[0]["o"], "h": max(x["h"] for x in bs_), "l": min(x["l"] for x in bs_),
                    "c": bs_[-1]["c"], "bars": bs_, "t": bs_[0]["t"]})
    return out


def _run_path(sym, lot, entry_date, spot, vol, call, budget, path, stop_mode, target_x, strike_mode, entry_frac_day):
    exp = monthly_expiry(entry_date)
    if (exp - entry_date).days <= 3:
        return None
    step = strike_step(spot, sym)
    t0 = ((exp - entry_date).days + entry_frac_day) / 365.0
    k = (math.floor(spot / step) + 1) * step if call else (math.ceil(spot / step) - 1) * step
    if strike_mode == "atm":
        k = round(spot / step) * step
        prem = bs(spot, k, t0, vol, call)
    else:
        prem = None
        for _ in range(60):
            p = bs(spot, k, t0, vol, call)
            if p * lot <= budget and p >= 0.5:
                prem = p
                break
            k = k + step if call else k - step
    if not prem or prem < 0.5:
        return None
    exit_by = exp - datetime.timedelta(days=3)
    peak = prem
    for n, (dj, hi, lo, cl, frac) in enumerate(path):
        tj = max((exp - dj).days + frac, 0) / 365.0
        best = bs(hi if call else lo, k, tj, vol, call)
        worst = bs(lo if call else hi, k, tj, vol, call)
        close_val = bs(cl, k, max((exp - dj).days, 0) / 365.0, vol, call)
        last = n == len(path) - 1
        if stop_mode == "intraday" and worst <= prem * 0.5:
            px, why = prem * 0.5, "STOP -50%"
        elif best >= prem * target_x:
            px, why = prem * target_x, f"TARGET +{int(round((target_x - 1) * 100))}%"
        elif stop_mode == "close" and close_val <= prem * 0.5:
            px, why = close_val, "STOP -50% (at close)"
        elif dj >= exit_by or last:
            px, why = close_val, ("EXPIRY -3D" if dj >= exit_by else "DAY 7")
        else:
            continue
        pnl = (px - prem) * lot - CHARGES
        return {"symbol": sym, "date": entry_date.isoformat(), "type": "CE" if call else "PE", "strike": k,
                "spot": round(spot, 2), "otm_pct": round(100 * abs(k - spot) / spot, 2), "premium": round(prem, 2),
                "cost": round(prem * lot), "exit": round(px, 2), "days": n, "why": why, "pnl": round(pnl), "win": pnl > 0}
    return None


def run_entry_time(engine) -> None:
    INTRA.clear()
    INTRA.update({"status": "running", "started": time.time(), "progress": ""})
    try:
        headers = engine.auth_headers()
        con = engine.contracts()
        data = INTRA_DATA.get("data") if time.time() - INTRA_DATA.get("at", 0) < 12 * 3600 else None
        data = dict(data) if data else {}
        for sym in ([] if data else UNIVERSE):
            info, code = con.get(sym), engine.resolve_equity(sym)
            if not info or not code or int(info.get("lot") or 1e9) > MAX_LOT:
                continue
            INTRA["progress"] = f"loading 15m history {sym} ({len(data)} done)"
            days = _days_from_15m(fetch_15m(headers, code))
            if len(days) > 80:
                data[sym] = (days, int(info["lot"]))
        INTRA_DATA.update({"data": data, "at": time.time()})
        INTRA["progress"] = "simulating"
        cands: Dict[str, Dict[datetime.date, List]] = {"10:30": {}, "close": {}}
        for sym, (days, lot) in data.items():
            for n in range(60, len(days) - 1):
                d = days[n]
                first = [b for b in d["bars"] if b["hm"] < "10:30"]   # bars 09:15-10:15, closed by 10:30
                rest = [b for b in d["bars"] if b["hm"] >= "10:30"]
                if len(first) < 4 or not rest:
                    continue
                part = {"t": d["t"], "o": first[0]["o"], "h": max(b["h"] for b in first), "l": min(b["l"] for b in first),
                        "c": first[-1]["c"]}
                hist = [{"t": x["t"], "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"]} for x in days[:n]]
                sc_morning = tech_score(hist + [part], n)
                sc_close = tech_score(hist + [{"t": d["t"], "o": d["o"], "h": d["h"], "l": d["l"], "c": d["c"]}], n)
                vol = hvol(hist + [part], n) * 1.15
                later = [(x["date"], x["h"], x["l"], x["c"], 0.0) for x in days[n + 1:n + 8]]
                if sc_morning:
                    path = [(d["date"], max(b["h"] for b in rest), min(b["l"] for b in rest), d["c"], 0.0)] + later
                    cands["10:30"].setdefault(d["date"], []).append((abs(sc_morning), sc_morning, sym, n, part["c"], vol, path, 0.2))
                if sc_close:
                    cands["close"].setdefault(d["date"], []).append((abs(sc_close), sc_close, sym, n, d["c"], vol, later, 0.0))
        results = {}
        # Midcap Nifty on its own (every signal, not competing with stocks for the 3 daily slots)
        mid = {e: {d: [c for c in lst if c[2] == "MIDCPNIFTY"] for d, lst in bd.items()} for e, bd in cands.items()}
        for entry, by_day in mid.items():
            for vname, mode, tx in (("current rules (stop -50% intraday, +100%)", "intraday", 2.0),
                                    ("stop -50% at close, target +100%", "close", 2.0)):
                busy, trades = {}, []
                for dte in sorted(by_day):
                    for _, sc, sym, n, spot, vol, path, frac in by_day[dte]:
                        if abs(sc) < 15 or busy.get(sym, -1) >= n:
                            continue
                        t = _run_path(sym, data[sym][1], dte, spot, vol, sc > 0, STRETCH_BUDGET, path, mode, tx, "budget", frac)
                        if t:
                            trades.append(t)
                            busy[sym] = n + max(t["days"], 0)
                results[f"MIDCPNIFTY only | {entry} | {vname}"] = {"all": stats(trades), "CE": stats([t for t in trades if t["type"] == "CE"]),
                                                                    "PE": stats([t for t in trades if t["type"] == "PE"]),
                                                                    "last": trades[-6:]}
        for entry, by_day in cands.items():
            for vname, mode, tx, sm in (("current rules (stop -50% intraday, +100%)", "intraday", 2.0, "budget"),
                                        ("stop -50% at close, target +50%", "close", 1.5, "budget"),
                                        ("NO target, stop -50% intraday, exit day 7", "intraday", 1e9, "budget"),
                                        ("NO target, stop -50% on closing basis, exit day 7", "close", 1e9, "budget"),
                                        ("NO target, trailing stop at half of best value", "trail", 1e9, "budget"),
                                        ("ATM, NO target, stop -50% intraday", "intraday", 1e9, "atm"),
                                        ("ATM, NO target, trailing half of best", "trail", 1e9, "atm")):
                busy, trades = {}, []
                for dte in sorted(by_day):
                    taken = 0
                    for _, sc, sym, n, spot, vol, path, frac in sorted(by_day[dte], key=lambda c: -c[0]):
                        if abs(sc) < 15 or taken >= 3 or busy.get(sym, -1) >= n:
                            continue
                        t = _run_path(sym, data[sym][1], dte, spot, vol, sc > 0, STRETCH_BUDGET, path, mode, tx, sm, frac)
                        if t:
                            trades.append(t)
                            busy[sym] = n + max(t["days"], 0)
                            taken += 1
                results[f"{entry} | {vname}"] = {"all": stats(trades), "CE": stats([t for t in trades if t["type"] == "CE"]),
                                                 "PE": stats([t for t in trades if t["type"] == "PE"])}
        span = [d[0][0]["date"] for d in data.values()]
        INTRA.update({"status": "done", "stocks": len(data), "results": results,
                      "from": min(span).isoformat() if span else None,
                      "days_per_stock": round(sum(len(d[0]) for d in data.values()) / max(len(data), 1)),
                      "seconds": round(time.time() - INTRA["started"])})
    except Exception as exc:
        logger.exception("BTST entry-time study failed")
        INTRA.update({"status": "failed", "error": repr(exc)})


def start_entry_time(engine) -> bool:
    if INTRA.get("status") == "running":
        return False
    threading.Thread(target=run_entry_time, args=(engine,), daemon=True, name="btst-entry-time").start()
    return True
