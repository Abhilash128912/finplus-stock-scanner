"""
FinPlus+ Crypto Delta - Multi-Timeframe Coiling & Squeeze Analytics
LuxAlgo-inspired 5m & 15m volatility squeeze, volume surge, and dynamic ATR targeting.
Implements authentic Pine Script LuxAlgo Range Detector (20, 1, 500/100).
"""

import time
from typing import Dict, Any, List, Optional, Tuple
import math
import numpy as np
from src.utils.time_and_logger import setup_logger
from src.analytics import luxalgo_range, order_flow

logger = setup_logger("MultiTimeframeCoiling")

def calc_rma(series: List[float], length: int) -> List[float]:
    """
    Exact Pine Script ta.rma parity:
    First value = SMA of the first `length` items.
    Subsequent values = (prev * (length - 1) + val) / length.
    """
    if len(series) < length:
        return [0.0] * len(series)
    rma = [0.0] * len(series)
    first_sma = sum(series[:length]) / float(length)
    rma[length - 1] = first_sma
    for i in range(length, len(series)):
        rma[i] = (rma[i - 1] * (length - 1) + series[i]) / float(length)
    return rma



MIN_BAR_FRACTION = 0.2   # volume pace judged with at least 3 of the 15 minutes counted
MAX_CHASE_ATR = 0.5      # skip if live price is already > 0.5 ATR beyond the box edge
MIN_BREAKOUT_VOLUME_RATIO = 1.2  # breakout bar must trade at least 1.2x its 20-bar average volume

class MultiTimeframeCoilingEngine:
    def __init__(self, range_length: int = 20, mult: float = 1.0, atr_length: int = 500):
        self.range_length = range_length
        self.mult = mult
        self.atr_length = atr_length

    @staticmethod
    def calculate_ema(prices: List[float], period: int) -> List[float]:
        """Calculates Exponential Moving Average across a series."""
        if not prices or len(prices) < period:
            return []
        ema = [sum(prices[:period]) / period]
        multiplier = 2.0 / (period + 1.0)
        for p in prices[period:]:
            ema.append((p - ema[-1]) * multiplier + ema[-1])
        return ema

    @staticmethod
    def calculate_atr(candles: List[Dict[str, Any]], period: int = 14) -> float:
        """Calculates Average True Range over the specified candle period."""
        if len(candles) < period + 1:
            return 0.0
        tr_list = []
        for i in range(1, len(candles)):
            h = float(candles[i].get("high", 0.0))
            l = float(candles[i].get("low", 0.0))
            prev_c = float(candles[i-1].get("close", 0.0))
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            tr_list.append(tr)
        
        if len(tr_list) < period:
            return 0.0
        return sum(tr_list[-period:]) / period

    def detect_luxalgo_range(self, candles_15m: List[Dict[str, Any]]) -> Dict[str, Any]:
        """LuxAlgo Range Detector exactly as on TradingView (length 20, mult 1.0, ATR 500) on closed 15m bars."""
        return luxalgo_range.detect(
            [float(c.get("high", 0.0)) for c in candles_15m],
            [float(c.get("low", 0.0)) for c in candles_15m],
            [float(c.get("close", 0.0)) for c in candles_15m],
            length=self.range_length, mult=self.mult, atr_len=self.atr_length)

    @staticmethod
    def calculate_sma(prices: List[float], period: int) -> List[float]:
        if len(prices) < period:
            return []
        out, run = [], sum(prices[:period])
        out.append(run / period)
        for i in range(period, len(prices)):
            run += prices[i] - prices[i - period]
            out.append(run / period)
        return out

    @staticmethod
    def _trendlines(times, closes, highs, lows, min_view_time, pivot_len=10, keep=4):
        """Falling lines through two lower swing highs and rising lines through two higher swing lows,
        carried right until a candle closes through them."""
        n = len(closes)
        out = []
        for kind, src, want_lower in (("resistance", highs, True), ("support", lows, False)):
            piv = []
            for i in range(pivot_len, n - pivot_len):
                w = src[i - pivot_len: i + pivot_len + 1]
                if src[i] == (max(w) if want_lower else min(w)):
                    piv.append(i)
            found = []
            for a, b in zip(piv, piv[1:]):
                if (src[b] < src[a]) if want_lower else (src[b] > src[a]):
                    slope = (src[b] - src[a]) / float(b - a)
                    end, broken = n - 1, False
                    for j in range(b + 1, n):
                        lvl = src[a] + slope * (j - a)
                        if (closes[j] > lvl) if want_lower else (closes[j] < lvl):
                            end, broken = j, True
                            break
                    if times[end] < min_view_time:
                        continue
                    found.append({"kind": kind, "t1": times[a], "p1": round(src[a], 4),
                                  "t2": times[end], "p2": round(src[a] + slope * (end - a), 4), "broken": broken})
            out.extend(found[-keep:])
        return out

    @staticmethod
    def _extended_levels(boxes, times, closes, highs, lows, min_view_time):
        """Each finished range's top and bottom carried to the right until a candle closes through it.
        Band = 0.25 x ATR14 above and below the level, so it is easy to see without covering candles."""
        n = len(closes)
        if n < 2:
            return []
        tr = [highs[0] - lows[0]] + [max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
                                     for i in range(1, n)]
        atr = [0.0] * n
        for i in range(n):
            w = tr[max(0, i - 13): i + 1]
            atr[i] = sum(w) / len(w)
        index = {t: i for i, t in enumerate(times)}
        out = []
        for b in boxes:
            if b.get("is_active"):
                continue
            start = index.get(b["end_time"])
            if start is None or start >= n - 1:
                continue
            for kind in ("top", "bottom"):
                lvl = float(b[kind])
                side = 1 if closes[start] > lvl else -1
                end, broken = n - 1, False
                for j in range(start + 1, n):
                    if (closes[j] - lvl) * side < 0:
                        end, broken = j, True
                        break
                if times[end] < min_view_time or end <= start:
                    continue
                band = round(atr[start] * 0.25, 6)
                out.append({"start_time": times[start], "end_time": times[end], "price": round(lvl, 4),
                            "upper": round(lvl + band, 4), "lower": round(lvl - band, 4),
                            "kind": kind, "broken": broken})
        return out

    def compute_chart_series(
        self,
        candles_15m: List[Dict[str, Any]],
        ltp_override: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Computes full 15m OHLCV, EMA 20/50, and historical + active LuxAlgo Range Detector boxes
        for real-time frontend charting.
        """
        if not candles_15m:
            return {"candles": [], "ema20": [], "ema50": [], "boxes": [], "current_box": None}

        ohlc = []
        closes = []
        highs = []
        lows = []
        times = []

        for c in candles_15m:
            t = int(c.get("time", 0))
            o = float(c.get("open", 0.0))
            h = float(c.get("high", 0.0))
            l = float(c.get("low", 0.0))
            cl = float(c.get("close", 0.0))
            v = float(c.get("volume", 0.0))
            times.append(t)
            closes.append(cl)
            highs.append(h)
            lows.append(l)
            ohlc.append({"time": t, "open": o, "high": h, "low": l, "close": cl, "volume": v})

        if ltp_override and ltp_override > 0 and ohlc:
            ohlc[-1]["close"] = float(ltp_override)
            ohlc[-1]["high"] = max(ohlc[-1]["high"], float(ltp_override))
            ohlc[-1]["low"] = min(ohlc[-1]["low"], float(ltp_override))
            closes[-1] = float(ltp_override)
            highs[-1] = ohlc[-1]["high"]
            lows[-1] = ohlc[-1]["low"]

        n_bars = len(ohlc)

        # EMAs & SMAs aligned with timestamps (EMA 8,13,21,40,55,81 + MA 50,100,200)
        ema20_vals = self.calculate_ema(closes, 20)
        ema50_vals = self.calculate_ema(closes, 50)
        ema20_series = [
            {"time": times[19 + i], "value": round(v, 4)}
            for i, v in enumerate(ema20_vals)
        ] if ema20_vals else []
        ema50_series = [
            {"time": times[49 + i], "value": round(v, 4)}
            for i, v in enumerate(ema50_vals)
        ] if ema50_vals else []

        # Show everything after the ATR warm-up (first 500 bars), never fewer than the last 200
        view_start = min(max(0, len(ohlc) - 200), 500)
        min_view_time = ohlc[view_start]["time"]
        emas: Dict[str, List[Dict[str, Any]]] = {}
        for p in (8, 13, 21, 40, 55, 81):
            vals = self.calculate_ema(closes, p)
            emas[str(p)] = [
                {"time": times[p - 1 + i], "value": round(v, 4)}
                for i, v in enumerate(vals)
                if times[p - 1 + i] >= min_view_time
            ] if vals else []

        smas: Dict[str, List[Dict[str, Any]]] = {}
        for p in (50, 100, 200):
            vals = self.calculate_sma(closes, p)
            smas[str(p)] = [
                {"time": times[p - 1 + i], "value": round(v, 4)}
                for i, v in enumerate(vals)
                if times[p - 1 + i] >= min_view_time
            ] if vals else []

        # LuxAlgo Range Detector boxes history
        tr = [highs[0] - lows[0]]
        for i in range(1, n_bars):
            tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))

        eff_atr_len = self.atr_length if n_bars >= self.atr_length + 1 else max(14, n_bars // 2)
        atr_series = calc_rma(tr, eff_atr_len)

        sma_series = [0.0] * n_bars
        for i in range(self.range_length - 1, n_bars):
            sma_series[i] = sum(closes[i - self.range_length + 1: i + 1]) / float(self.range_length)

        boxes: List[Dict[str, Any]] = []
        active_idx = -1
        bx_right = -1
        prev_count = 1

        for n in range(self.range_length - 1, n_bars):
            curr_ma = sma_series[n]
            curr_atr = atr_series[n] * self.mult
            if curr_ma == 0.0 or curr_atr == 0.0:
                continue

            count = 0
            for i in range(self.range_length):
                if abs(closes[n - i] - curr_ma) > curr_atr:
                    count += 1

            left_idx = max(0, n - self.range_length)
            if count == 0 and prev_count != 0:
                if active_idx >= 0 and left_idx <= bx_right:
                    b = boxes[active_idx]
                    b["top"] = round(max(curr_ma + curr_atr, b["top"]), 4)
                    b["bottom"] = round(min(curr_ma - curr_atr, b["bottom"]), 4)
                    b["mid"] = round((b["top"] + b["bottom"]) / 2.0, 4)
                    b["end_time"] = times[n]
                    bx_right = n
                else:
                    top = round(curr_ma + curr_atr, 4)
                    bot = round(curr_ma - curr_atr, 4)
                    boxes.append({
                        "start_time": times[left_idx],
                        "end_time": times[n],
                        "top": top,
                        "bottom": bot,
                        "mid": round((top + bot) / 2.0, 4),
                        "status": "unbroken",
                        "is_active": True
                    })
                    active_idx = len(boxes) - 1
                    bx_right = n
            elif active_idx >= 0:
                b = boxes[active_idx]
                b["end_time"] = times[n]
                bx_right = n
                if closes[n] > b["top"]:
                    b["status"] = "bull_breakout"
                    b["is_active"] = False
                    active_idx = -1
                elif closes[n] < b["bottom"]:
                    b["status"] = "bear_breakdown"
                    b["is_active"] = False
                    active_idx = -1

            prev_count = count

        levels = self._extended_levels(boxes, times, closes, highs, lows, min_view_time)
        trendlines = self._trendlines(times, closes, highs, lows, min_view_time)

        current_box = boxes[-1] if boxes else None
        if current_box and current_box["mid"] > 0:
            current_box = {
                **current_box,
                "width_pct": round(((current_box["top"] - current_box["bottom"]) / current_box["mid"]) * 100.0, 2)
            }

        return {
            "candles": ohlc[view_start:],
            "ema20": [e for e in ema20_series if e["time"] >= min_view_time],
            "ema50": [e for e in ema50_series if e["time"] >= min_view_time],
            "emas": emas,
            "smas": smas,
            "boxes": [b for b in boxes if b["end_time"] >= min_view_time],
            "levels": levels,
            "trendlines": trendlines,
            "current_box": current_box
        }

    def analyze_symbol(
        self,
        symbol: str,
        candles_15m: List[Dict[str, Any]],
        candles_5m: Optional[List[Dict[str, Any]]] = None,
        ltp_override: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Runs complete 15m / 5m multi-timeframe squeeze analysis for an instrument.
        """
        if not candles_15m or len(candles_15m) < 20:
            return {
                "symbol": symbol,
                "status": "INSUFFICIENT_DATA",
                "confluence_score": 0,
                "directive": "HOLD_CASH",
                "reason": "Insufficient 15m candle history"
            }

        # Box, EMAs, ATR and average volume use CLOSED candles. The still-forming bar is kept aside:
        # its volume pace (projected to a full 15 min) confirms a LIVE breakout without waiting for the close.
        forming = None
        bar_frac = 1.0
        last_t = candles_15m[-1].get("time")
        if isinstance(last_t, (int, float)) and last_t + 900 > time.time():
            forming = candles_15m[-1]
            bar_frac = max(0.0, min(1.0, (time.time() - last_t) / 900.0))
            candles_15m = candles_15m[:-1]
        if len(candles_15m) < 21:
            return {
                "symbol": symbol,
                "status": "INSUFFICIENT_DATA",
                "confluence_score": 0,
                "directive": "HOLD_CASH",
                "reason": "Insufficient closed 15m candle history"
            }

        closes_15m = [float(c.get("close", 0.0)) for c in candles_15m]
        volumes_15m = [float(c.get("volume", 0.0) or 0.0) for c in candles_15m]
        last_closed = closes_15m[-1]

        ltp = float(ltp_override) if ltp_override and ltp_override > 0 else last_closed

        # 1. Moving Averages (20 EMA & 50 EMA)
        ema20_series = self.calculate_ema(closes_15m, 20)
        ema50_series = self.calculate_ema(closes_15m, 50) if len(closes_15m) >= 50 else []
        ema20 = ema20_series[-1] if ema20_series else ltp
        ema50 = ema50_series[-1] if ema50_series else ema20

        # 2. Authentic LuxAlgo Range Detection
        # Box from closed bars; the live price is tested against it.
        rng_box = self.detect_luxalgo_range(candles_15m)
        is_coiling = bool(rng_box["coiling"])
        box_live = bool(rng_box["live"])
        if rng_box["has_box"]:
            box_top, box_bottom, box_mid = rng_box["top"], rng_box["bottom"], rng_box["mid"]
        else:  # no LuxAlgo range yet: nothing to break (no made-up box)
            box_top = box_bottom = box_mid = ltp
        box_width_pct = ((box_top - box_bottom) / box_mid * 100.0) if box_mid > 0 else 0.0

        # 3. Volume Surge Ratio
        # Volume of the latest CLOSED bar vs the 20 before it. Missing volume = unknown (None), never "normal".
        avg_vol_20 = sum(volumes_15m[-20:]) / 20.0
        if forming is not None:
            curr_vol = float(forming.get("volume", 0.0) or 0.0) / max(bar_frac, MIN_BAR_FRACTION)
        else:
            curr_vol = volumes_15m[-1]
        vol_ratio = round(curr_vol / avg_vol_20, 2) if (avg_vol_20 > 0 and curr_vol > 0) else None

        # 4. ATR for dynamic SL / Targets
        atr = self.calculate_atr(candles_15m, 14)
        if atr <= 0:
            atr = ltp * 0.01  # 1% fallback

        # 5. Multi-timeframe 5m alignment
        five_min_aligned = False
        five_min_bias = "NEUTRAL"
        if candles_5m and len(candles_5m) >= 20:
            closes_5m = [float(c.get("close", 0.0)) for c in candles_5m]
            ema20_5m = self.calculate_ema(closes_5m, 20)
            if ema20_5m:
                if closes_5m[-1] > ema20_5m[-1]:
                    five_min_bias = "BULLISH"
                else:
                    five_min_bias = "BEARISH"

        # 6. Confluence Scoring
        # A. Compression Points (0-35)
        compression_pts = 0
        if not rng_box["has_box"]:
            compression_pts = 0  # no range, no squeeze points
        elif box_width_pct <= 1.5:
            compression_pts = 35
        elif box_width_pct <= 2.5:
            compression_pts = 25
        elif box_width_pct <= 3.5:
            compression_pts = 15
        elif box_width_pct <= 5.0:
            compression_pts = 5

        # B. Trend Alignment (0-30)
        # Check against both moving averages and breakdown/breakout relative to LuxAlgo Box
        trend_pts = 0
        trend_bias = "NEUTRAL"

        # Live breakout: price beyond the box now, but not chased more than MAX_CHASE_ATR beyond it.
        chased = (ltp - box_top > MAX_CHASE_ATR * atr) or (box_bottom - ltp > MAX_CHASE_ATR * atr)
        # Only a live LuxAlgo box (forming, or ended within 5 bars) can trigger - never an old box
        is_breakdown = box_live and ltp < box_bottom and not chased
        is_breakout = box_live and ltp > box_top and not chased

        # Order flow on the breakout (bar delta, trigger candle, rejection wick, value area)
        flow = None
        if is_breakout or is_breakdown:
            try:
                import pandas as pd
                fdf = pd.DataFrame([{"Open": float(c.get("open", 0)), "High": float(c.get("high", 0)),
                                     "Low": float(c.get("low", 0)), "Close": float(c.get("close", 0)),
                                     "Volume": float(c.get("volume", 0) or 0)} for c in candles_15m],
                                   index=pd.to_datetime([int(c.get("time", 0)) for c in candles_15m], unit="s", utc=True))
                frow = None
                if forming is not None:
                    frow = pd.Series({"Open": float(forming.get("open", ltp)), "High": float(forming.get("high", ltp)),
                                      "Low": float(forming.get("low", ltp)), "Close": ltp,
                                      "Volume": float(forming.get("volume", 0) or 0)})
                flow = order_flow.analyze(fdf, frow, ltp, 1 if is_breakout else -1)
            except Exception as flow_err:
                logger.debug(f"Order flow skipped for {symbol}: {flow_err}")

        if (ema20 > ema50 and ltp >= ema20) or (is_breakout and ltp > ema50):
            trend_pts = 30
            trend_bias = "BULLISH"
        elif (ema20 < ema50 and ltp <= ema20) or (is_breakdown and ltp < ema50):
            trend_pts = 30
            trend_bias = "BEARISH"
        elif abs(ltp - ema20) / ltp < 0.005:
            trend_pts = 15
            trend_bias = "COILING_AT_EMA"

        # C. Volume Surge (0-20)
        vol_pts = 0
        if vol_ratio is not None:
            if vol_ratio >= 2.0:
                vol_pts = 20
            elif vol_ratio >= 1.5:
                vol_pts = 15
            elif vol_ratio >= 1.2:
                vol_pts = 10
        volume_confirmed = vol_ratio is not None and vol_ratio >= MIN_BREAKOUT_VOLUME_RATIO

        # D. 5m MTF Confirmation (0-15)
        mtf_pts = 0
        if five_min_bias == trend_bias and trend_bias in ["BULLISH", "BEARISH"]:
            mtf_pts = 15
            five_min_aligned = True
        elif five_min_bias == "NEUTRAL":
            mtf_pts = 8

        total_confluence = compression_pts + trend_pts + vol_pts + mtf_pts

        # 7. Directive & Order Triggers (Pure Trailing Stop-Loss — No Target Cap)
        directive = "HOLD_CASH"
        action = None
        stop_loss = None
        reason = ""

        # Breakout Above Box Top
        if is_breakout and (trend_bias == "BULLISH" or ltp > ema50):
            if flow is not None and not flow["ok"]:
                directive = "WATCH_BREAKOUT"
                reason = "Breakout skipped - order flow against it: " + "; ".join(flow["reasons"])
            elif total_confluence >= 80 and volume_confirmed:
                directive = "LONG_BREAKOUT"
                action = "BUY_LONG"
                # Stop Loss: Robust structural invalidation (box_bottom), 1.8x ATR, with 1.5% min floor & 3.5% max cap
                structural_sl = box_bottom if box_bottom < ltp else (ltp - 1.8 * atr)
                atr_sl = ltp - (1.8 * atr)
                min_pct_sl = ltp * 0.985 # 1.5% minimum stop distance
                candidate_sl = min(structural_sl, atr_sl, min_pct_sl)
                max_allowed_sl = ltp * 0.965 # 3.5% maximum risk ceiling
                stop_loss = round(max(candidate_sl, max_allowed_sl), 4)
                sl_dist_pct = ((ltp - stop_loss) / ltp) * 100.0
                reason = f"Live 15m breakout above {box_top:,.2f} above 50 EMA ({ema50:,.2f}) with {vol_ratio}x volume pace (SL: {sl_dist_pct:.2f}% | Trailing)"
            else:
                directive = "WATCH_BREAKOUT"
                reason = f"Breaching box top {box_top:,.2f} above 50 EMA ({ema50:,.2f}) but awaiting volume confirmation (volume {vol_ratio}x, need {MIN_BREAKOUT_VOLUME_RATIO}x; score {total_confluence}/100)"

        # Breakdown Below Box Bottom
        elif is_breakdown and (trend_bias == "BEARISH" or ltp < ema50):
            if flow is not None and not flow["ok"]:
                directive = "WATCH_BREAKDOWN"
                reason = "Breakdown skipped - order flow against it: " + "; ".join(flow["reasons"])
            elif total_confluence >= 80 and volume_confirmed:
                directive = "SHORT_BREAKDOWN"
                action = "SELL_SHORT"
                # Stop Loss: Robust structural invalidation (box_top), 1.8x ATR, with 1.5% min floor & 3.5% max cap
                structural_sl = box_top if box_top > ltp else (ltp + 1.8 * atr)
                atr_sl = ltp + (1.8 * atr)
                min_pct_sl = ltp * 1.015 # 1.5% minimum stop distance
                candidate_sl = max(structural_sl, atr_sl, min_pct_sl)
                max_allowed_sl = ltp * 1.035 # 3.5% maximum risk ceiling
                stop_loss = round(min(candidate_sl, max_allowed_sl), 4)
                sl_dist_pct = ((stop_loss - ltp) / ltp) * 100.0
                reason = f"Live 15m breakdown below {box_bottom:,.2f} under 50 EMA ({ema50:,.2f}) with {vol_ratio}x volume pace (SL: {sl_dist_pct:.2f}% | Trailing)"
            else:
                directive = "WATCH_BREAKDOWN"
                reason = f"Breaching box bottom {box_bottom:,.2f} under 50 EMA ({ema50:,.2f}) but awaiting volume confirmation (volume {vol_ratio}x, need {MIN_BREAKOUT_VOLUME_RATIO}x; score {total_confluence}/100)"

        elif not rng_box["has_box"]:
            directive = "STANDBY"
            reason = "No range on the 15m chart right now - waiting for a new range to form."

        elif not box_live:
            directive = "STANDBY"
            reason = (f"No live range: the last range ({box_bottom:,.2f} - {box_top:,.2f}) ended "
                      f"{rng_box.get('age_bars', '?')} candles ago. Waiting for a new range.")

        # Coiling Inside Tight Box
        elif is_coiling or (rng_box["has_box"] and box_width_pct <= 2.0):
            directive = "COILING_COMPRESSION"
            reason = f"Coiling inside {box_width_pct:.2f}% volatility squeeze ({box_bottom:,.2f} - {box_top:,.2f}). Primed for ignition."

        else:
            directive = "STANDBY"
            reason = f"Range-bound consolidation ({box_bottom:,.2f} - {box_top:,.2f}). Distance to breakdown: {abs(ltp - box_bottom)/ltp*100:.2f}%"

        if chased and action is None:
            reason = f"Move already extended beyond the box (> {MAX_CHASE_ATR} ATR): skipped, no chasing"

        return {
            "symbol": symbol,
            "ltp": ltp,
            "box_top": round(box_top, 4),
            "box_bottom": round(box_bottom, 4),
            "box_mid": round(box_mid, 4),
            "box_width_pct": round(box_width_pct, 2),
            "range_box": {"live": box_live, "has_box": rng_box["has_box"], "age_bars": rng_box["age_bars"],
                          "atr_len_used": rng_box["atr_len_used"]},
            "order_flow": flow,
            "vol_ratio": vol_ratio,
            "ema20": round(ema20, 4),
            "ema50": round(ema50, 4),
            "atr": round(atr, 4),
            "trend_bias": trend_bias,
            "five_min_bias": five_min_bias,
            "five_min_aligned": five_min_aligned,
            "confluence_score": total_confluence,
            "score_breakdown": {
                "compression_pts": compression_pts,
                "trend_pts": trend_pts,
                "volume_pts": vol_pts,
                "mtf_pts": mtf_pts
            },
            "directive": directive,
            "action": action,
            "entry_price": ltp if action else None,
            "stop_loss": stop_loss,
            "exit_strategy": "TRAILING_STOP_LOSS",
            "reason": reason
        }
