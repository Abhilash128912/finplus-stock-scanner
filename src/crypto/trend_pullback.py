"""
Trend-continuation (pullback) setup for Delta coins - TEST mode (scorecard only).

Same rules as the MCX trend study (commodity app src/analytics/trend_study.py), on 15m candles
(dicts with time/open/high/low/close/volume, oldest first):
  long  close > EMA200, EMA20 > EMA50, EMA50 rising over 8 bars; one of the last 4 bars dipped to within
        0.25 ATR of EMA20 and none closed below EMA50; this bar is green, above EMA20 and above the
        previous bar's high. Stop = lowest low of the last 4 bars - 0.1 ATR (risk 0.4-2.5 ATR).
  short is the mirror. Filters: volume >= 1.3x the 20-bar average and EMA20-EMA50 gap >= 0.5 ATR.
Target 1R. Picks go to the Journal with score 85 (below the 90 phone bar).
"""
from typing import Any, Dict, List, Optional

WARMUP = 220
MIN_VOLUME_RATIO = 1.3
MIN_GAP_ATR = 0.5
TEST_SCORE = 85.0


def _ema(vals: List[float], n: int) -> List[float]:
    k = 2.0 / (n + 1)
    out, e = [], vals[0]
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def signals(c: List[Dict[str, Any]], last_only: bool = False, filtered: bool = True) -> List[Dict[str, Any]]:
    n = len(c)
    if n < WARMUP + 2:
        return []
    cl = [float(x["close"]) for x in c]
    hi = [float(x["high"]) for x in c]
    lo = [float(x["low"]) for x in c]
    op = [float(x["open"]) for x in c]
    vo = [float(x.get("volume") or 0) for x in c]
    e20, e50, e200 = _ema(cl, 20), _ema(cl, 50), _ema(cl, 200)
    tr = [hi[0] - lo[0]] + [max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])) for i in range(1, n)]
    out = []
    rng = [n - 1] if last_only else range(WARMUP, n)
    for i in rng:
        a = sum(tr[i - 13:i + 1]) / 14.0
        if a <= 0:
            continue
        vavg = sum(vo[i - 20:i]) / 20.0
        vr = vo[i] / vavg if vavg > 0 else 0.0
        gap = abs(e20[i] - e50[i]) / a
        for d in (1, -1):
            if d > 0:
                ok = (cl[i] > e200[i] and e20[i] > e50[i] and e50[i] > e50[i - 8]
                      and any(lo[j] <= e20[j] + 0.25 * a for j in range(i - 3, i + 1))
                      and all(cl[j] >= e50[j] for j in range(i - 3, i + 1))
                      and cl[i] > op[i] and cl[i] > e20[i] and cl[i] > hi[i - 1])
                stop = min(lo[i - 3:i + 1]) - 0.1 * a
            else:
                ok = (cl[i] < e200[i] and e20[i] < e50[i] and e50[i] < e50[i - 8]
                      and any(hi[j] >= e20[j] - 0.25 * a for j in range(i - 3, i + 1))
                      and all(cl[j] <= e50[j] for j in range(i - 3, i + 1))
                      and cl[i] < op[i] and cl[i] < e20[i] and cl[i] < lo[i - 1])
                stop = max(hi[i - 3:i + 1]) + 0.1 * a
            if not ok:
                continue
            risk = abs(cl[i] - stop)
            if risk < 0.4 * a or risk > 2.5 * a:
                continue
            if filtered and (vr < MIN_VOLUME_RATIO or gap < MIN_GAP_ATR):
                continue
            out.append({"i": i, "dir": d, "entry": cl[i], "stop": stop, "vol_ratio": round(vr, 2), "gap_atr": round(gap, 2),
                        "time": c[i]["time"]})
    return out


def latest(c15: List[Dict[str, Any]], now: float) -> Optional[Dict[str, Any]]:
    """Signal on the last CLOSED 15m bar, or None."""
    if not c15:
        return None
    bars = c15[:-1] if int(c15[-1]["time"]) + 900 > now else c15
    s = signals(bars, last_only=True)
    return s[-1] if s else None


def journal_pick(symbol: str, s: Dict[str, Any], display: str) -> Dict[str, Any]:
    d = s["dir"]
    risk = abs(s["entry"] - s["stop"])
    side = "uptrend: pullback to EMA20 bought" if d > 0 else "downtrend: bounce to EMA20 sold"
    return {
        "source": "delta",
        "market": "CRYPTO",
        "symbol": symbol,
        "direction": "LONG" if d > 0 else "SHORT",
        "entry": round(s["entry"], 6),
        "stop_loss": round(s["stop"], 6),
        "target": round(s["entry"] + d * risk, 6),
        "instrument": display or symbol,
        "score": TEST_SCORE,
        "reason": (f"Crypto trend pullback TEST (scorecard only) - {side}; volume {s['vol_ratio']}x, "
                   f"EMA gap {s['gap_atr']} ATR; target 1R")[:300],
    }
