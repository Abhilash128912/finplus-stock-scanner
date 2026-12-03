"""Crypto backtest: the live LuxAlgo range-breakout setup vs EMA-cross strategies on Delta 15m candles.

Same data for every strategy. Signals are judged on CLOSED 15m bars and filled at the NEXT bar's open
(no look-ahead). Stops/targets are checked against each bar's high/low; if a bar touches both, the stop
is assumed first (conservative). Costs: COST_PER_SIDE_PCT per entry and per exit (Delta taker fee +
GST + slippage).

Live setup exits copy the Journal paper rules for CRYPTO: engine stop, target 2R, stop to break-even
after +1R, close after 24 h.
"""
import bisect
import threading
import time
from typing import Any, Dict, List, Optional

COST_PER_SIDE_PCT = 0.08   # 0.05% taker + 18% GST (~0.059%) + ~0.02% slippage
REWARD_R = 2.0
MAX_HOLD_BARS = 96          # 24 h of 15m bars
WINDOW_15M = 600            # same history the live scanner gives the engine
WINDOW_5M = 100

STATE: Dict[str, Any] = {"status": "idle"}
_lock = threading.Lock()


def fetch_history(session, base_url: str, symbol: str, resolution: str, start: int, end: int) -> List[Dict[str, Any]]:
    """Paged Delta history (the API returns at most ~2000 bars per call)."""
    step = {"5m": 300, "15m": 900}[resolution]
    out: Dict[int, Dict[str, Any]] = {}
    t = start
    while t < end:
        t2 = min(end, t + step * 1500)
        for attempt in range(3):
            try:
                r = session.get(f"{base_url}/v2/history/candles",
                                params={"resolution": resolution, "symbol": symbol, "start": t, "end": t2}, timeout=15)
                if r.status_code == 200:
                    for c in r.json().get("result", []) or []:
                        out[int(c["time"])] = {"time": int(c["time"]), "open": float(c["open"]), "high": float(c["high"]),
                                               "low": float(c["low"]), "close": float(c["close"]),
                                               "volume": float(c.get("volume") or 0)}
                    break
            except Exception:
                pass
            time.sleep(1.5 * (attempt + 1))
        t = t2
        time.sleep(0.25)
    return [out[k] for k in sorted(out)]


def _ema(vals: List[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(vals)
    if len(vals) < n:
        return out
    e = sum(vals[:n]) / n
    out[n - 1] = e
    k = 2.0 / (n + 1)
    for i in range(n, len(vals)):
        e = (vals[i] - e) * k + e
        out[i] = e
    return out


def _atr14(c: List[Dict[str, Any]], i: int) -> float:
    lo = max(1, i - 13)
    trs = [max(c[j]["high"] - c[j]["low"], abs(c[j]["high"] - c[j - 1]["close"]), abs(c[j]["low"] - c[j - 1]["close"]))
           for j in range(lo, i + 1)]
    return sum(trs) / len(trs) if trs else 0.0


def _managed_stop(entry: float, direction: int, atr: float) -> float:
    """Live engine's stop when there is no box edge to lean on: 1.8 ATR, at least 1.5%, at most 3.5%."""
    if direction > 0:
        return max(min(entry - 1.8 * atr, entry * 0.985), entry * 0.965)
    return min(max(entry + 1.8 * atr, entry * 1.015), entry * 1.035)


class _Trade:
    def __init__(self, direction: int, entry: float, stop: float, i: int, t: int, target: Optional[float]):
        self.d, self.entry, self.stop, self.init_stop, self.i, self.t = direction, entry, stop, stop, i, t
        self.target = target
        self.risk = abs(entry - stop)


def _close(tr: _Trade, price: float, t: int, why: str) -> Dict[str, Any]:
    gross = (price - tr.entry) / tr.entry * 100.0 * tr.d
    return {"dir": "LONG" if tr.d > 0 else "SHORT", "entry_time": tr.t, "exit_time": t, "entry": round(tr.entry, 6),
            "exit": round(price, 6), "why": why, "gross_pct": round(gross, 3),
            "net_pct": round(gross - 2 * COST_PER_SIDE_PCT, 3)}


def _manage(tr: _Trade, bar: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
    """Journal rules on one bar: stop (incl. break-even), 2R target, break-even after +1R, 24 h max."""
    hi, lo = bar["high"], bar["low"]
    if tr.d > 0:
        if bar["open"] <= tr.stop:
            return _close(tr, bar["open"], bar["time"], "STOP_GAP")
        if lo <= tr.stop:
            return _close(tr, tr.stop, bar["time"], "STOP" if tr.stop == tr.init_stop else "BREAKEVEN")
        if tr.target and hi >= tr.target:
            return _close(tr, tr.target, bar["time"], "TARGET")
        if tr.risk > 0 and hi - tr.entry >= tr.risk:
            tr.stop = max(tr.stop, tr.entry)
    else:
        if bar["open"] >= tr.stop:
            return _close(tr, bar["open"], bar["time"], "STOP_GAP")
        if hi >= tr.stop:
            return _close(tr, tr.stop, bar["time"], "STOP" if tr.stop == tr.init_stop else "BREAKEVEN")
        if tr.target and lo <= tr.target:
            return _close(tr, tr.target, bar["time"], "TARGET")
        if tr.risk > 0 and tr.entry - lo >= tr.risk:
            tr.stop = min(tr.stop, tr.entry)
    if i - tr.i + 1 >= MAX_HOLD_BARS:
        return _close(tr, bar["close"], bar["time"], "MAX_24H")
    return None


def run_live_setup(engine, c15: List[Dict[str, Any]], c5: List[Dict[str, Any]], first: int) -> List[Dict[str, Any]]:
    trades: List[Dict[str, Any]] = []
    t5 = [c["time"] for c in c5]
    pos: Optional[_Trade] = None
    for i in range(first, len(c15) - 1):
        if pos is not None:
            done = _manage(pos, c15[i], i)
            if done:
                trades.append(done)
                pos = None
            continue
        bar_end = c15[i]["time"] + 900
        k = bisect.bisect_right(t5, bar_end - 300)  # 5m bars closed by the 15m close
        a = engine.analyze_symbol("BT", c15[max(0, i - WINDOW_15M + 1): i + 1], c5[max(0, k - WINDOW_5M): k],
                                  c15[i]["close"])
        act = a.get("action")
        if act in ("BUY_LONG", "SELL_SHORT") and a.get("stop_loss"):
            d = 1 if act == "BUY_LONG" else -1
            nxt = c15[i + 1]
            entry, stop = nxt["open"], float(a["stop_loss"])
            if (d > 0 and stop >= entry) or (d < 0 and stop <= entry):
                continue  # gapped through the stop before we could fill
            tgt = entry + d * REWARD_R * abs(entry - stop)
            pos = _Trade(d, entry, stop, i + 1, nxt["time"], tgt)
            done = _manage(pos, nxt, i + 1)  # the fill bar itself can hit stop/target
            if done:
                trades.append(done)
                pos = None
    return trades


def live_signals(engine, c15, c5, first):
    """Engine verdict on every closed bar (computed once, shared by all filter variants)."""
    t5 = [c["time"] for c in c5]
    sig: Dict[int, Any] = {}
    for i in range(first, len(c15) - 1):
        k = bisect.bisect_right(t5, c15[i]["time"] + 600)
        a = engine.analyze_symbol("BT", c15[max(0, i - WINDOW_15M + 1): i + 1], c5[max(0, k - WINDOW_5M): k],
                                  c15[i]["close"])
        act = a.get("action")
        if act in ("BUY_LONG", "SELL_SHORT") and a.get("stop_loss"):
            sig[i] = (1 if act == "BUY_LONG" else -1, float(a["stop_loss"]))
    return sig


def hourly_ema(c15, n=200):
    """EMA of 1-hour closes, known at each 15m bar's close (only completed hours)."""
    hours = [(c["time"] + 900, c["close"]) for c in c15 if (c["time"] + 900) % 3600 == 0]
    e = _ema([h[1] for h in hours], n)
    ends = [h[0] for h in hours]
    out = []
    for c in c15:
        j = bisect.bisect_right(ends, c["time"] + 900) - 1
        out.append(e[j] if j >= 0 else None)
    return out


def simulate(c15, first, sig, allow, reward: float = REWARD_R) -> List[Dict[str, Any]]:
    trades: List[Dict[str, Any]] = []
    pos: Optional[_Trade] = None
    for i in range(first, len(c15) - 1):
        if pos is not None:
            done = _manage(pos, c15[i], i)
            if done:
                trades.append(done)
                pos = None
            continue
        if i not in sig:
            continue
        d, stop = sig[i]
        if not allow(i, d):
            continue
        nxt = c15[i + 1]
        entry = nxt["open"]
        if (d > 0 and stop >= entry) or (d < 0 and stop <= entry):
            continue
        pos = _Trade(d, entry, stop, i + 1, nxt["time"], entry + d * reward * abs(entry - stop))
        done = _manage(pos, nxt, i + 1)
        if done:
            trades.append(done)
            pos = None
    return trades


def run_ema_cross(c15: List[Dict[str, Any]], first: int, fast: int, slow: int, managed: bool) -> List[Dict[str, Any]]:
    """managed=False: classic always-in (reverse on each opposite cross).
    managed=True: enter on the cross, then the same stop / 2R / break-even / 24 h exits as the live setup."""
    closes = [c["close"] for c in c15]
    ef, es = _ema(closes, fast), _ema(closes, slow)
    trades: List[Dict[str, Any]] = []
    pos: Optional[_Trade] = None
    for i in range(first, len(c15) - 1):
        if managed and pos is not None:
            done = _manage(pos, c15[i], i)
            if done:
                trades.append(done)
                pos = None
                continue
        if None in (ef[i], es[i], ef[i - 1], es[i - 1]):
            continue
        up = ef[i - 1] <= es[i - 1] and ef[i] > es[i]
        down = ef[i - 1] >= es[i - 1] and ef[i] < es[i]
        if not (up or down):
            continue
        d = 1 if up else -1
        nxt = c15[i + 1]
        if managed:
            if pos is not None:
                continue
            stop = _managed_stop(nxt["open"], d, _atr14(c15, i))
            pos = _Trade(d, nxt["open"], stop, i + 1, nxt["time"], nxt["open"] + d * REWARD_R * abs(nxt["open"] - stop))
            done = _manage(pos, nxt, i + 1)
            if done:
                trades.append(done)
                pos = None
        else:
            if pos is not None:
                trades.append(_close(pos, nxt["open"], nxt["time"], "OPPOSITE_CROSS"))
            pos = _Trade(d, nxt["open"], 0.0, i + 1, nxt["time"], None)
    if pos is not None:  # still open at the end: mark to the last close
        trades.append(_close(pos, c15[-1]["close"], c15[-1]["time"], "END_OF_TEST"))
    return trades


def stats(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not trades:
        return {"trades": 0, "wins": 0, "win_rate": None, "net_pct": 0.0, "avg_pct": None,
                "profit_factor": None, "max_drawdown_pct": 0.0, "best_pct": None, "worst_pct": None}
    net = [t["net_pct"] for t in trades]
    wins = [x for x in net if x > 0]
    loss = [x for x in net if x <= 0]
    eq = peak = dd = 0.0
    for x in net:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return {"trades": len(net), "wins": len(wins), "win_rate": round(100.0 * len(wins) / len(net), 1),
            "net_pct": round(sum(net), 2), "avg_pct": round(sum(net) / len(net), 3),
            "profit_factor": round(sum(wins) / abs(sum(loss)), 2) if loss and sum(loss) != 0 else None,
            "max_drawdown_pct": round(dd, 2), "best_pct": max(net), "worst_pct": min(net)}


STRATEGIES = ("live_setup", "ema20_50_classic", "ema20_50_managed", "ema9_21_classic", "ema9_21_managed")


MOMENTUM_STRATEGIES = ("live_setup", "momentum_2R", "momentum_1R", "live_plus_momentum_2R")
PULLBACK_STRATEGIES = ("live_setup", "pullback_1R", "pullback_1.5R", "pullback_unfiltered_1R", "live_plus_pullback_1R")
TREND_STRATEGIES = ("live_setup", "longs_only_above_1h_ema200", "both_with_1h_ema200", "shorts_only")


def run(feed, engine, symbols: List[str], days: int, mode: str = "compare") -> None:
    now = int(time.time()) // 900 * 900  # last fully closed 15m boundary
    test_start = now - days * 86400
    out: Dict[str, Any] = {"status": "running", "started": time.time(), "days": days, "symbols": symbols, "mode": mode,
                           "cost_per_side_pct": COST_PER_SIDE_PCT, "progress": [], "per_symbol": {}, "trades": {}}
    with _lock:
        STATE.clear()
        STATE.update(out)
    base = feed.base_url
    try:
        for sym in symbols:
            STATE["progress"].append(f"{sym}: fetching")
            warm = 220 * 4 + 40 if mode == "trend" else WINDOW_15M + 10  # 1h EMA200 needs ~9 days more
            c15 = [c for c in fetch_history(feed.session, base, sym, "15m", test_start - warm * 900, now)
                   if c["time"] + 900 <= now]
            c5 = fetch_history(feed.session, base, sym, "5m", test_start - (WINDOW_5M + 10) * 300, now)
            first = bisect.bisect_left([c["time"] for c in c15], test_start)
            if len(c15) < WINDOW_15M + 50 or first < WINDOW_15M - 1:
                STATE["per_symbol"][sym] = {"error": f"not enough history ({len(c15)} bars)"}
                continue
            STATE["progress"][-1] = f"{sym}: replaying {len(c15) - first} bars"
            if mode == "momentum":
                from src.crypto import momentum_breakout as mbo
                live = live_signals(engine, c15, c5, first)
                mo = {x["i"]: (x["dir"], x["stop"]) for x in mbo.signals(c15) if x["i"] >= first}
                both = dict(mo)
                both.update(live)
                res = {"live_setup": simulate(c15, first, live, lambda i, d: True),
                       "momentum_2R": simulate(c15, first, mo, lambda i, d: True, 2.0),
                       "momentum_1R": simulate(c15, first, mo, lambda i, d: True, 1.0),
                       "live_plus_momentum_2R": simulate(c15, first, both, lambda i, d: True, 2.0)}
            elif mode == "pullback":
                from src.crypto import trend_pullback as tpb
                live = live_signals(engine, c15, c5, first)
                pb = {x["i"]: (x["dir"], x["stop"]) for x in tpb.signals(c15) if x["i"] >= first}
                pbu = {x["i"]: (x["dir"], x["stop"]) for x in tpb.signals(c15, filtered=False) if x["i"] >= first}
                both = dict(pb)
                both.update(live)
                res = {"live_setup": simulate(c15, first, live, lambda i, d: True),
                       "pullback_1R": simulate(c15, first, pb, lambda i, d: True, 1.0),
                       "pullback_1.5R": simulate(c15, first, pb, lambda i, d: True, 1.5),
                       "pullback_unfiltered_1R": simulate(c15, first, pbu, lambda i, d: True, 1.0),
                       "live_plus_pullback_1R": simulate(c15, first, both, lambda i, d: True, 1.0)}
            elif mode == "trend":
                sig = live_signals(engine, c15, c5, first)
                e200 = hourly_ema(c15, 200)
                closes = [c["close"] for c in c15]
                above = lambda i: e200[i] is not None and closes[i] > e200[i]
                below = lambda i: e200[i] is not None and closes[i] < e200[i]
                res = {"live_setup": simulate(c15, first, sig, lambda i, d: True),
                       "longs_only_above_1h_ema200": simulate(c15, first, sig, lambda i, d: d < 0 or above(i)),
                       "both_with_1h_ema200": simulate(c15, first, sig, lambda i, d: above(i) if d > 0 else below(i)),
                       "shorts_only": simulate(c15, first, sig, lambda i, d: d < 0)}
            else:
                res = {"live_setup": run_live_setup(engine, c15, c5, first),
                       "ema20_50_classic": run_ema_cross(c15, first, 20, 50, False),
                       "ema20_50_managed": run_ema_cross(c15, first, 20, 50, True),
                       "ema9_21_classic": run_ema_cross(c15, first, 9, 21, False),
                       "ema9_21_managed": run_ema_cross(c15, first, 9, 21, True)}
            buy_hold = (c15[-1]["close"] - c15[first]["open"]) / c15[first]["open"] * 100.0
            STATE["per_symbol"][sym] = {"bars": len(c15) - first, "bars_5m": len(c5),
                                        "from": c15[first]["time"], "to": c15[-1]["time"],
                                        "buy_and_hold_pct": round(buy_hold, 2),
                                        **{k: stats(v) for k, v in res.items()}}
            STATE["trades"][sym] = res
            STATE["progress"][-1] = f"{sym}: done"
        totals = {}
        for k in (TREND_STRATEGIES if mode == "trend" else PULLBACK_STRATEGIES if mode == "pullback"
                  else MOMENTUM_STRATEGIES if mode == "momentum" else STRATEGIES):
            allt = [t for s in STATE["trades"].values() for t in s.get(k, [])]
            allt.sort(key=lambda t: t["exit_time"])
            totals[k] = stats(allt)
        STATE["totals"] = totals
        STATE["status"] = "done"
    except Exception as exc:  # keep whatever finished
        STATE["status"] = "error"
        STATE["error"] = repr(exc)
    STATE["finished"] = time.time()


def start(feed, engine, symbols: List[str], days: int, mode: str = "compare") -> bool:
    if STATE.get("status") == "running":
        return False
    threading.Thread(target=run, args=(feed, engine, symbols, days, mode), daemon=True, name="crypto-backtest").start()
    return True
