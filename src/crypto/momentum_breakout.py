"""
Momentum breakout (TEST, scorecard only) - catches trend legs that start without a LuxAlgo range.

Long: a closed 15m candle closes above the highest high of the previous 24 candles (6 hours), on volume
>= 2x the 20-candle average, with the close above EMA50. Short is the mirror (below the lowest low, below EMA50).
Stop = 1.2 x ATR14 from the entry; the Journal's crypto rules do the rest (2R target, break-even at 1R, 24 h).
"""
from typing import Any, Dict, List, Optional

LOOKBACK = 24
MIN_VOL_X = 2.0
STOP_ATR = 1.2
TEST_SCORE = 85.0


def _ema(vals: List[float], n: int) -> List[float]:
    k, e, out = 2.0 / (n + 1), vals[0], []
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def signals(c: List[Dict[str, Any]], last_only: bool = False) -> List[Dict[str, Any]]:
    n = len(c)
    if n < 80:
        return []
    cl = [float(x["close"]) for x in c]
    hi = [float(x["high"]) for x in c]
    lo = [float(x["low"]) for x in c]
    vo = [float(x.get("volume") or 0) for x in c]
    e50 = _ema(cl, 50)
    tr = [hi[0] - lo[0]] + [max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])) for i in range(1, n)]
    out = []
    for i in ([n - 1] if last_only else range(60, n)):
        a = sum(tr[i - 13:i + 1]) / 14.0
        vavg = sum(vo[i - 20:i]) / 20.0
        if a <= 0 or vavg <= 0:
            continue
        vx = vo[i] / vavg
        if vx < MIN_VOL_X:
            continue
        hh, ll = max(hi[i - LOOKBACK:i]), min(lo[i - LOOKBACK:i])
        if cl[i] > hh and cl[i] > e50[i]:
            d = 1
        elif cl[i] < ll and cl[i] < e50[i]:
            d = -1
        else:
            continue
        out.append({"i": i, "dir": d, "entry": cl[i], "stop": cl[i] - d * STOP_ATR * a, "vol_x": round(vx, 1),
                    "level": hh if d > 0 else ll, "time": c[i]["time"]})
    return out


def latest(c15: List[Dict[str, Any]], now: float) -> Optional[Dict[str, Any]]:
    if not c15:
        return None
    bars = c15[:-1] if int(c15[-1]["time"]) + 900 > now else c15
    s = signals(bars, last_only=True)
    return s[-1] if s else None


def journal_pick(symbol: str, s: Dict[str, Any], display: str) -> Dict[str, Any]:
    d = s["dir"]
    return {"source": "delta", "market": "CRYPTO", "symbol": symbol, "direction": "LONG" if d > 0 else "SHORT",
            "entry": round(s["entry"], 6), "stop_loss": round(s["stop"], 6), "instrument": display or symbol,
            "score": TEST_SCORE,
            "reason": (f"Crypto momentum breakout TEST (scorecard only) - closed {'above the 6h high' if d > 0 else 'below the 6h low'} "
                       f"{s['level']:.6g} on {s['vol_x']}x volume")[:300]}
