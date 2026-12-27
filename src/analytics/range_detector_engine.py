"""
FinPlus+ LuxAlgo Range Detector & Key Levels Engine
Generates explicit actionable directives for:
1. Stock Options: BUY CE (Call) vs BUY PE (Put)
2. Intraday Cash: BUY / LONG vs SELL / SHORT with exact SL and Target price levels
3. Index Options: Generates both Call (CE) and Put (PE) strikes for Sensex and Nifty
"""

import math
import numpy as np
import pandas as pd
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone

from src.utils.time_and_logger import get_utc_iso, setup_logger
from src.analytics import order_flow

logger = setup_logger("RangeDetectorEngine")

def calc_rma(series: pd.Series, length: int) -> pd.Series:
    """
    Exact Pine Script ta.rma parity:
    First value = SMA of the first `length` true ranges.
    Subsequent values = (prev * (length - 1) + tr) / length.
    Replaces ewm(adjust=False) to achieve zero seeding divergence.
    """
    vals = series.to_numpy(dtype=float)
    rma = np.empty_like(vals)
    rma[:] = np.nan
    
    if len(vals) < length:
        return pd.Series(rma, index=series.index)
        
    first_sma = np.mean(vals[:length])
    rma[length - 1] = first_sma
    for i in range(length, len(vals)):
        rma[i] = (rma[i - 1] * (length - 1) + vals[i]) / length
        
    return pd.Series(rma, index=series.index)

def calc_atr(df: pd.DataFrame, length: int = 500) -> pd.Series:
    high = df['High']
    low = df['Low']
    close = df['Close']
    prev_close = close.shift(1)
    
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    
    # Exact ATR length without silent downscaling
    return calc_rma(tr, length)

def calc_intraday_vwap(df: pd.DataFrame) -> pd.Series:
    typical_price = (df['High'] + df['Low'] + df['Close']) / 3.0
    vol = df['Volume'].replace(0, 1)
    dates = pd.Series(pd.to_datetime(df.index).date, index=df.index)  # Series key: no slow axis lookup
    tp_vol = typical_price * vol
    cum_tp_vol = tp_vol.groupby(dates).cumsum()
    cum_vol = vol.groupby(dates).cumsum()
    return cum_tp_vol / cum_vol

MAX_CHASE_ATR = 0.5       # no entry more than 0.5 ATR past the level
MAX_SPIKE_ATR = 2.0        # blow-off guard: no entry while the current candle's range > 2 ATR
STRONG_MOVER_PCT = 2.5     # beyond this day move an entry must come from a fresh tight base
MAX_STOP_PCT = 1.2         # skip when the structural stop is wider than 1.2%
MIN_VOLUME_PACE = 1.5      # forming-bar volume projected to a full bar vs 20-bar average
OPENING_VOLUME_PACE = 1.2  # first 30 minutes (09:15-09:45): the 20-bar average includes busy opens, so 1.5x is too strict
TREND_VOLUME_PACE = 1.2    # trend-continuation entries need volume at least 1.2x normal
TREND_MAX_VWAP_ATR = 2.0   # ...and price within 2 ATR(14) of VWAP (not stretched; steady trends sit ~1.5 ATR away)
MIN_BAR_FRACTION = 0.2     # judge volume pace with at least 3 of 15 minutes counted


def split_forming_bar(df: pd.DataFrame):
    """(closed_bars, forming_row_or_None, elapsed_fraction). A bar is forming if start + 15 min is in the future."""
    if len(df) < 2:
        return df.copy(), None, 1.0
    last = pd.Timestamp(df.index[-1])
    if last.tz is None:
        last = last.tz_localize("Asia/Kolkata")
    now = pd.Timestamp.now(tz="Asia/Kolkata")
    if last + pd.Timedelta(minutes=15) > now:
        frac = max(0.0, min(1.0, (now - last).total_seconds() / 900.0))
        return df.iloc[:-1].copy(), df.iloc[-1], frac
    return df.copy(), None, 1.0


class RangeDetectorEngine:
    def __init__(self, length: int = 20, mult: float = 1.0, atr_len: int = 100, min_history_bars: Optional[int] = None, break_window_bars: int = 5, legacy_half_mode: bool = False):
        self.length = length
        self.mult = mult
        self.atr_len = atr_len
        self.break_window_bars = break_window_bars
        self.legacy_half_mode = legacy_half_mode
        # Minimum bars rule: atr_len + range_len + 2, not a fixed 520
        # Enough bars to start (ATR 100); the full ATR length (LuxAlgo default 500) is used once history allows
        self.min_history_bars = min_history_bars if min_history_bars is not None else (min(self.atr_len, 100) + self.length + 2)
        self.skipped_insufficient_history_count = 0
        logger.info(f"Initialized RangeDetectorEngine: length={self.length}, mult={self.mult}, atr_len={self.atr_len}, min_history_bars={self.min_history_bars}, break_window={self.break_window_bars}, legacy_half={self.legacy_half_mode}")

    def evaluate_instrument(self, raw_df: pd.DataFrame, meta: Dict[str, Any]) -> Dict[str, Any]:
        symbol = meta.get("symbol", "UNKNOWN")
        if raw_df.empty or len(raw_df) < self.min_history_bars:
            self.skipped_insufficient_history_count += 1
            logger.debug(f"insufficient history for {symbol}: has {len(raw_df)} bars (requires {self.min_history_bars})")
            return {
                "symbol": symbol,
                "status": "INSUFFICIENT_DATA",
                "bars_count": len(raw_df),
                "required_bars": self.min_history_bars,
                "timestamp_utc": get_utc_iso()
            }

        # Market Holiday & Freshness Gate: Prevent stale yesterday candles from triggering on holidays
        try:
            from src.utils.indian_market_calendar import get_current_ist_datetime, is_nse_holiday
            today_date = get_current_ist_datetime().date()
            last_candle_date = pd.to_datetime(raw_df.index[-1]).date()
            is_hol, hol_name = is_nse_holiday(today_date)

            if is_hol:
                status_desc = f"Exchange Closed ({hol_name})"
                last_price = float(raw_df['Close'].iloc[-1])
                return {
                    "symbol": symbol,
                    "category": meta.get("category", "STOCK"),
                    "status": "MARKET_CLOSED_HOLIDAY",
                    "signal_direction": 0,
                    "confluence_score": 0,
                    "ignition_state": "MARKET_CLOSED",
                    "tier_label": "STANDBY (MARKET CLOSED)",
                    "reason": status_desc,
                    "last_price": round(last_price, 2),
                    "timestamp_utc": get_utc_iso(),
                    "intraday_action_badge": "HOLD CASH",
                    "option_directive_badge": "MARKET CLOSED",
                    "is_closed_candle": True
                }
        except Exception:
            pass
            
        df = raw_df.copy()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
            
        # ITEM C: CLOSED CANDLES ONLY
        # Strictly slice off the forming unclosed candle. All range, ATR, EMA50, and breakout logic
        # must be computed purely on closed bars.
        closed_df, forming_row, bar_frac = split_forming_bar(df)
        
        # ATR length resolution (configurable vs effective)
        if self.legacy_half_mode:
            eff_atr_len = min(500, max(14, len(closed_df) // 2))
        else:
            # LuxAlgo default ATR(500) as on TradingView; shorter only while older history is still loading
            eff_atr_len = max(14, min(self.atr_len, len(closed_df) - self.length - 2))

        # Indicators
        closed_df['atr'] = calc_atr(closed_df, eff_atr_len) * self.mult
        closed_df['sma'] = closed_df['Close'].rolling(self.length).mean()
        closed_df['vwap'] = calc_intraday_vwap(closed_df)
        closed_df['vol_ma20'] = closed_df['Volume'].rolling(20).mean()
        # 50 EMA Trend Gate
        closed_df['ema50'] = closed_df['Close'].ewm(span=50, adjust=False).mean()
        
        # Daily Key Levels
        dates = pd.Series(pd.to_datetime(closed_df.index).date, index=closed_df.index)
        daily = closed_df.groupby(dates).agg({'High': 'max', 'Low': 'min', 'Close': 'last'})
        if len(daily) < 2:
            pdh = float(closed_df['High'].max())
            pdl = float(closed_df['Low'].min())
            pdc = float(closed_df['Close'].iloc[0])
        else:
            prev_day = daily.iloc[-2]
            pdh = float(prev_day['High'])
            pdl = float(prev_day['Low'])
            pdc = float(prev_day['Close'])
            
        closes = closed_df['Close'].values
        volumes = closed_df['Volume'].values
        vol_ma = closed_df['vol_ma20'].values
        atr_vals = closed_df['atr'].values
        sma_vals = closed_df['sma'].values
        vwap_vals = closed_df['vwap'].values
        
        n_bars = len(closed_df)
        bx_right = -1
        bx_left = -1
        bx_top = np.nan
        bx_bottom = np.nan
        os_state = 0
        prev_count = 1
        is_coiling = False
        
        # "All closes of the last `length` bars within ATR of the mean" for every bar at once
        # (same result as counting bar by bar, ~20x faster)
        from numpy.lib.stride_tricks import sliding_window_view
        _cl = np.asarray(closes, dtype=float)
        _win_max = np.full(n_bars, np.nan)
        _win_min = np.full(n_bars, np.nan)
        if n_bars >= self.length:
            _w = sliding_window_view(_cl, self.length)
            _win_max[self.length - 1:] = _w.max(axis=1)
            _win_min[self.length - 1:] = _w.min(axis=1)
        _sma = np.asarray(sma_vals, dtype=float)
        _atr = np.asarray(atr_vals, dtype=float)
        with np.errstate(invalid="ignore"):
            _inside = ((_win_max - _sma) <= _atr) & ((_sma - _win_min) <= _atr)

        for n in range(self.length, n_bars):
            curr_ma = sma_vals[n]
            curr_atr = atr_vals[n]
            if np.isnan(curr_ma) or np.isnan(curr_atr):
                continue

            count = 0 if _inside[n] else 1

            if count == 0 and prev_count != 0:
                if (n - self.length) <= bx_right and not np.isnan(bx_top):
                    bx_top = max(curr_ma + curr_atr, bx_top)
                    bx_bottom = min(curr_ma - curr_atr, bx_bottom)
                    bx_right = n
                else:
                    bx_right = n
                    bx_left = n - self.length
                    bx_top = curr_ma + curr_atr
                    bx_bottom = curr_ma - curr_atr
                    os_state = 0
            elif count == 0:
                bx_right = n
                
            prev_count = count
            
            if not np.isnan(bx_top) and n <= bx_right + self.break_window_bars:
                if os_state == 0:
                    if closes[n] > bx_top:
                        os_state = 1
                    elif closes[n] < bx_bottom:
                        os_state = -1
                elif os_state == 1 and closes[n] < bx_bottom:
                    os_state = -1
                elif os_state == -1 and closes[n] > bx_top:
                    os_state = 1
            else:
                os_state = 0
                
            if n == n_bars - 1:
                is_coiling = (count == 0)

        last_closed_price = float(closes[-1])
        last_vwap = float(vwap_vals[-1]) if not np.isnan(vwap_vals[-1]) else last_closed_price
        last_vol = float(volumes[-1])
        last_vma = float(vol_ma[-1]) if not np.isnan(vol_ma[-1]) else 1.0
        rvol = round(last_vol / max(1.0, last_vma), 2)
        pct_change_pdc = round(((last_closed_price - pdc) / pdc) * 100.0, 2)
        
        # LuxAlgo Range Detector box = the ONLY trigger level (same as the TradingView indicator:
        # length 20, mult 1.0, ATR 500 on 15m). A box is tradable while the range is still forming or
        # for break_window_bars after it ended; an old box from earlier days never triggers.
        has_box = not np.isnan(bx_top)
        box_age_bars = (n_bars - 1 - bx_right) if has_box else None
        box_live = has_box and box_age_bars <= self.break_window_bars
        range_top_val = float(bx_top) if has_box else last_closed_price
        range_bot_val = float(bx_bottom) if has_box else last_closed_price
        range_mid_val = (range_top_val + range_bot_val) / 2.0
        box_start_ts = closed_df.index[bx_left] if (has_box and 0 <= bx_left < n_bars) else None
        box_end_ts = closed_df.index[bx_right] if (has_box and 0 <= bx_right < n_bars) else None
        _today = pd.Timestamp(closed_df.index[-1]).date()
        _live_day = pd.Timestamp(forming_row.name).date() if forming_row is not None else _today
        try:
            _tb = closed_df[[pd.Timestamp(t).date() == _live_day for t in closed_df.index]]
            _day_open = float(_tb["Open"].iloc[0]) if len(_tb) else (float(forming_row["Open"]) if forming_row is not None else None)
        except Exception:
            _day_open = None
        box_formed_today = bool(box_start_ts is not None and pd.Timestamp(box_start_ts).date() == _today)
        effective_resistance = range_top_val
        effective_support = range_bot_val
        has_tight_base = box_formed_today  # a strong mover may only enter from a range that formed today
        _atr_now = float(atr_vals[-1]) if (len(atr_vals) and not np.isnan(atr_vals[-1])) else 0.0

        # 50 EMA Trend Confirmation & Proximity Metrics
        ema50_vals = closed_df['ema50'].values
        last_ema50 = float(ema50_vals[-1]) if not np.isnan(ema50_vals[-1]) else last_closed_price
        ema50_dist_pct = round(((last_closed_price - last_ema50) / last_ema50) * 100.0, 2)
        
        is_index = (meta.get("category") == "INDEX_OPTIONS")
        _bar_t = (forming_row.name if forming_row is not None else closed_df.index[-1])
        try:
            _bar_min = int(_bar_t.hour) * 60 + int(_bar_t.minute)
        except Exception:
            _bar_min = 600
        need_pace = OPENING_VOLUME_PACE if _bar_min < 9 * 60 + 45 else MIN_VOLUME_PACE
        max_dist_pct = 2.0 if is_index else 3.5  # Max safe proximity from 50 EMA to avoid chasing overextended moves
        
        above_ema50 = last_closed_price > last_ema50
        below_ema50 = last_closed_price < last_ema50
        ema50_near_long = (0.0 < ema50_dist_pct <= max_dist_pct)
        ema50_near_short = (-max_dist_pct <= ema50_dist_pct < 0.0)

        # =============================================================
        # v2.8 SIGNAL LOGIC (live trigger, no anticipation, no chasing)
        # Levels (box / tight base / EMA / VWAP / ATR / avg volume) come from CLOSED bars.
        # The trade decision uses the LIVE price and the forming bar's volume pace.
        # Base score max 80 here; the scheduler adds up to 20 for market-trend alignment.
        # =============================================================
        dist_to_top_pct = round(((effective_resistance - last_closed_price) / effective_resistance) * 100.0, 2)
        dist_to_bot_pct = round(((last_closed_price - effective_support) / effective_support) * 100.0, 2)
        below_ema50 = last_closed_price < last_ema50
        live_px = float(meta.get("live_ltp") or 0.0) or (float(forming_row["Close"]) if forming_row is not None else last_closed_price)
        raw_atr = float(atr_vals[-1]) if (len(atr_vals) and not np.isnan(atr_vals[-1])) else last_closed_price * 0.01
        # Today's volatility (ATR 14 on 15m). The box uses ATR 500 (TradingView); the chase and spike
        # guards use whichever is larger, so on a fast day a normal breakout candle is not called "late".
        try:
            _atr14 = float(calc_atr(closed_df, 14).iloc[-1])
        except Exception:
            _atr14 = 0.0
        guard_atr = max(raw_atr, _atr14 if _atr14 == _atr14 else 0.0)
        if forming_row is not None and last_vma > 0:
            vol_pace = round((float(forming_row["Volume"]) / max(bar_frac, MIN_BAR_FRACTION)) / last_vma, 2)
        else:
            vol_pace = rvol
        is_index = (meta.get("category") == "INDEX_OPTIONS")
        day_chg = round(((live_px - pdc) / pdc) * 100.0, 2) if pdc > 0 else 0.0
        vwap_gap = round(((live_px - last_vwap) / last_vwap) * 100.0, 2) if last_vwap > 0 else 0.0
        spike_bar = forming_row if forming_row is not None else closed_df.iloc[-1]
        spike_atr = (float(spike_bar["High"]) - float(spike_bar["Low"])) / guard_atr if guard_atr > 0 else 0.0
        max_stop_pct = 0.6 if is_index else MAX_STOP_PCT

        pts_range = pts_ema50 = pts_vwap = pts_volume = pts_pdh_pdl = pts_flow = 0
        order_flow_res = None
        signal_direction = 0
        ignition_state = "NEUTRAL"
        tier_label = "CONSOLIDATION"
        if not has_box:
            tier_label = "NO RANGE"
            reason = "No 15m range on the chart. No breakout setup."
        elif not box_live:
            _where = "below" if live_px < range_bot_val else ("above" if live_px > range_top_val else "inside")
            tier_label = "NO LIVE RANGE"
            reason = (f"Last range ({range_bot_val:.2f}-{range_top_val:.2f}) ended {box_age_bars} candles ago; "
                      f"price is {_where} it. Breakout window over - waiting for a new range.")
        else:
            reason = "Inside the live 15m range. Waiting for a breakout."
        stop_level = None

        up = box_live and live_px > effective_resistance
        down = box_live and live_px < effective_support
        if up or down:
            d = 1 if up else -1
            level = effective_resistance if up else effective_support
            beyond = (live_px - level) * d
            on_trend_side = (live_px > last_ema50) if up else (live_px < last_ema50)
            vwap_side = (live_px > last_vwap) if up else (live_px < last_vwap)
            if beyond > MAX_CHASE_ATR * guard_atr:
                ignition_state = "LATE_SKIPPED"
                tier_label = "LATE - NOT CHASED"
                reason = f"Already {beyond / guard_atr:.1f} ATR past the level ({level:.2f}). Not chasing."
            elif spike_atr > MAX_SPIKE_ATR:
                ignition_state = "BLOWOFF_WAIT"
                tier_label = "WAIT - SPIKE CANDLE"
                reason = f"Current candle is {spike_atr:.1f} ATR long (blow-off risk). Wait for a fresh base."
            elif d * day_chg > STRONG_MOVER_PCT and not has_tight_base:
                ignition_state = "AWAITING_BASE_FORMATION"
                tier_label = "WAIT FOR FRESH BASE"
                reason = f"Strong mover ({day_chg:+.2f}% on day): only a range that formed today counts. Wait for a new range."
            elif not on_trend_side:
                ignition_state = "REJECTED_EMA50"
                tier_label = "DISQUALIFIED (WRONG SIDE OF 50 EMA)"
                reason = f"{'Long' if up else 'Short'} against the 15m 50 EMA ({last_ema50:.2f})."
            elif not vwap_side:
                ignition_state = "REJECTED_VWAP"
                tier_label = "DISQUALIFIED (WRONG SIDE OF VWAP)"
                reason = f"{'Long below' if up else 'Short above'} day VWAP ({last_vwap:.2f})."
            elif vol_pace < need_pace and not is_index:  # indices have no traded volume
                ignition_state = "AWAITING_VOLUME"
                tier_label = "WATCH - NEEDS VOLUME"
                reason = f"Through {level:.2f} but volume pace only {vol_pace:.2f}x (need {need_pace}x)."
            else:
                # Stop: the closer of the opposite side of the tight base and 1 ATR from entry
                if up:
                    stop_level = max(effective_support, live_px - raw_atr)
                else:
                    stop_level = min(effective_resistance, live_px + raw_atr)
                stop_pct = abs(live_px - stop_level) / live_px * 100.0
                if stop_pct > max_stop_pct:
                    ignition_state = "REJECTED_WIDE_STOP"
                    tier_label = "SKIPPED (STOP TOO WIDE)"
                    reason = f"Stop {stop_pct:.2f}% away (limit {max_stop_pct}%)."
                    stop_level = None
                else:
                    flow = order_flow.analyze(closed_df, forming_row, live_px, d, book=meta.get("book"))
                    order_flow_res = flow
                if stop_level is not None and order_flow_res is not None and not order_flow_res["ok"]:
                    ignition_state = "REJECTED_ORDER_FLOW"
                    tier_label = "SKIPPED (ORDER FLOW AGAINST)"
                    reason = "Order flow against the move: " + "; ".join(order_flow_res["reasons"])
                    stop_level = None
                elif stop_level is not None:
                    signal_direction = d
                    pts_range = 25
                    pts_flow = int(order_flow_res["points"]) if order_flow_res else 0
                    if is_index:
                        pts_volume = 20  # no index volume; options also need the strong market-trend gate (CTI >= 30)
                    else:
                        pts_volume = 30 if vol_pace >= 3.0 else (25 if vol_pace >= 2.0 else 20)
                    pts_vwap = 10
                    pts_ema50 = 10
                    pts_pdh_pdl = 5 if ((up and live_px > pdh) or (down and live_px < pdl)) else 0
                    ignition_state = "BULLISH_IGNITION" if up else "BEARISH_IGNITION"
                    tier_label = "LIVE BREAKOUT" if up else "LIVE BREAKDOWN"
                    reason = (f"Live {'breakout above' if up else 'breakdown below'} {level:.2f}, volume pace {vol_pace:.1f}x, "
                              f"{day_chg:+.2f}% on day, stop {stop_level:.2f} ({stop_pct:.2f}%)"
                              + (f" | order flow: {'; '.join(order_flow_res['reasons'])}" if order_flow_res and order_flow_res['reasons'] else ""))
        elif box_live and ((0.0 <= dist_to_top_pct <= 0.7 and above_ema50) or (0.0 <= dist_to_bot_pct <= 0.7 and below_ema50)):
            ignition_state = "PRE_IGNITION_WATCH"
            tier_label = "WATCH ONLY (NEAR LEVEL)"
            reason = f"Coiled near level ({effective_resistance:.2f} / {effective_support:.2f}). Watch only - no trade until it breaks."
        elif is_coiling:
            ignition_state = "COILING_ALERT"
            tier_label = "PRE-IGNITION SQUEEZE"
            reason = "Spring coiled: 20 closed candles compressed within +/-1 ATR band."

        # Trend continuation (cash and stock options, not indices): no live range, but the stock is clearly
        # trending with the market - below yesterday's low, VWAP and the 50-EMA for a short (mirror for a long),
        # volume at least 1.2x, and not stretched (within 1 ATR of VWAP). The scanner also requires a strong
        # market trend in the same direction (|CTI| >= 60) before it becomes a trade.
        if (signal_direction == 0 and ignition_state == "NEUTRAL" and not is_index and _atr14 == _atr14 and _atr14 > 0
                and 9 * 60 + 45 <= _bar_min <= 14 * 60 + 45 and last_vwap > 0):
            for d in (-1, 1):
                trending = ((live_px < pdl and live_px < last_vwap and live_px < last_ema50) if d < 0 else
                            (live_px > pdh and live_px > last_vwap and live_px > last_ema50))
                if not trending:
                    continue
                if abs(live_px - last_vwap) > TREND_MAX_VWAP_ATR * _atr14:
                    ignition_state, tier_label = "TREND_STRETCHED", "TREND - TOO FAR FROM VWAP"
                    reason = f"Trending {'down' if d < 0 else 'up'} but {abs(live_px - last_vwap) / _atr14:.1f} ATR from VWAP. Wait for a pullback."
                    break
                if vol_pace < TREND_VOLUME_PACE:
                    ignition_state, tier_label = "TREND_AWAITING_VOLUME", "TREND - NEEDS VOLUME"
                    reason = f"Trending {'down' if d < 0 else 'up'}; volume pace {vol_pace:.2f}x (need {TREND_VOLUME_PACE}x)."
                    break
                recent = closed_df.iloc[-3:]
                if d < 0:
                    stop_level = max(float(recent["High"].max()), last_vwap) + 0.1 * _atr14
                else:
                    stop_level = min(float(recent["Low"].min()), last_vwap) - 0.1 * _atr14
                stop_pct = abs(live_px - stop_level) / live_px * 100.0
                if stop_pct > max_stop_pct or stop_pct <= 0:
                    ignition_state, tier_label = "REJECTED_WIDE_STOP", "SKIPPED (STOP TOO WIDE)"
                    reason = f"Trend stop {stop_pct:.2f}% away (limit {max_stop_pct}%)."
                    stop_level = None
                    break
                flow = order_flow.analyze(closed_df, forming_row, live_px, d, book=meta.get("book"))
                order_flow_res = flow
                if not flow["ok"]:
                    ignition_state, tier_label = "REJECTED_ORDER_FLOW", "SKIPPED (ORDER FLOW AGAINST)"
                    reason = "Order flow against the trend: " + "; ".join(flow["reasons"])
                    stop_level = None
                    break
                signal_direction = d
                ignition_state = "TREND_SHORT" if d < 0 else "TREND_LONG"
                tier_label = "TREND CONTINUATION"
                # Scored strictly so only the best trend trades reach 90 (phone) once the market adds its 20:
                # structure 40 + volume up to 20 + order flow up to 15 + relative move up to 10 (capped 80 here).
                pts_range = 25
                pts_vwap = pts_ema50 = pts_pdh_pdl = 5
                pts_volume = 20 if vol_pace >= 3.0 else (15 if vol_pace >= 2.0 else (10 if vol_pace >= 1.5 else 0))
                pts_flow = int(flow["points"])
                _mv = -d * day_chg  # how far the stock has moved with the trend today (%)
                pts_flow += 10 if _mv >= 3.0 else (5 if _mv >= 2.0 else 0)
                reason = (f"Trend {'short' if d < 0 else 'long'}: {'below' if d < 0 else 'above'} "
                          f"{'yesterday low' if d < 0 else 'yesterday high'} ({pdl if d < 0 else pdh:.2f}), VWAP ({last_vwap:.2f}) "
                          f"and 50 EMA, volume {vol_pace:.1f}x, stop {stop_level:.2f} ({stop_pct:.2f}%)"
                          + (f" | order flow: {'; '.join(flow['reasons'])}" if flow["reasons"] else ""))
                break

        points_breakdown = {
            "range_breakout_pts": pts_range,
            "ema50_pts": pts_ema50,
            "vwap_pts": pts_vwap,
            "volume_pts": pts_volume,
            "pdh_pdl_pts": pts_pdh_pdl,
            "order_flow_pts": pts_flow,
            "total_score": min(95, pts_range + pts_ema50 + pts_vwap + pts_volume + pts_pdh_pdl + pts_flow)
        }
        confluence_score = points_breakdown["total_score"]

        # -------------------------------------------------------------
        # EXPLICIT ACTION DIRECTIVES (CE / PE vs INTRADAY CASH BUY / SELL)
        # -------------------------------------------------------------
        category = meta.get("category", "STOCK_OPTIONS")
        strike_step = meta.get("strike_step", 50)
        atm_strike = int(round(last_closed_price / strike_step) * strike_step)
        
        is_cash_segment = (category == "INTRADAY_CASH")
        
        if is_cash_segment:
            call_strike_name = "-"
            put_strike_name = "-"
            option_action_badge = "EQUITY CASH ONLY"
            option_directive_text = "Cash equity setup (High momentum runner, not an F&O contract)."
        else:
            # Dual Contracts: Call (CE) & Put (PE) for F&O Stocks / Indices
            call_strike_name = f"{symbol} {atm_strike} CE"
            put_strike_name = f"{symbol} {atm_strike} PE"
            option_action_badge = "WAITING"
            option_directive_text = "No breakout active. Avoid options."

        intraday_action_badge = "SIT OUT"
        intraday_directive_text = "Price inside range. Avoid fresh cash entries."
        
        underlying_sl = 0.0
        underlying_target = 0.0
        recommended_contract = None
        risk_management = {}
        
        # Anti-circuit verification for cash equities
        anti_circuit_status = "SAFE"
        if is_cash_segment:
            if abs(pct_change_pdc) >= 9.5:
                anti_circuit_status = "EXTREME_CIRCUIT_DANGER"
            elif abs(pct_change_pdc) >= 4.75 and (meta.get("turnover_cr") is None or meta["turnover_cr"] < 5.0):
                anti_circuit_status = "CIRCUIT_RISK_WARNING"   # a big move with unknown turnover is not called safe

        if signal_direction == 1: # Bullish
            if not is_cash_segment:
                option_action_badge = f"BUY {call_strike_name} (CALL)"
                recommended_contract = call_strike_name
            intraday_action_badge = f"BUY / LONG INTRADAY"
            
            underlying_sl = round(stop_level, 2)
            risk_amt = max(live_px - underlying_sl, live_px * 0.003)
            underlying_target = round(live_px + (risk_amt * 2.0), 2)
            
            if ignition_state == "PRE_IGNITION_LONG":
                if not is_cash_segment:
                    option_directive_text = f"⚡ EARLY ATM CALL: BUY {call_strike_name} | Coiled at launchpad (Breakout Trigger: ₹{range_top_val:.2f}). Target ₹{underlying_target}."
                intraday_directive_text = f"⚡ EARLY ENTRY: BUY {symbol} @ ₹{live_px:.2f} (Trigger: ₹{range_top_val:.2f}) | SL: ₹{underlying_sl:.2f} | Target: ₹{underlying_target:.2f} (1:2 R:R)"
            else:
                if not is_cash_segment:
                    option_directive_text = f"BUY {call_strike_name} | {'Trend continuation up' if ignition_state.startswith('TREND') else 'Spot > Range Top'}. Target underlying ₹{underlying_target}."
                intraday_directive_text = f"BUY {symbol} @ ₹{live_px} | SL: ₹{underlying_sl} | Target: ₹{underlying_target} (1:2 R:R) | Exit by 15:15 IST"
            
            if category == "INDEX_OPTIONS":
                risk_management = {
                    "contract_type": "WEEKLY_CALL",
                    "action": f"BUY {call_strike_name}",
                    "premium_stop_loss_pct": meta.get("max_sl_premium_pct", 45.0),
                    "premium_target_pct": meta.get("target_gain_pct", 180.0),
                    "capital_guidance": "Small capital allocation. Max 45% premium SL, 180%+ Target."
                }
            elif category == "STOCK_OPTIONS":
                risk_management = {
                    "contract_type": "MONTHLY_CALL_ATM",
                    "action": f"BUY {call_strike_name}",
                    "underlying_entry": live_px,
                    "underlying_sl": underlying_sl,
                    "underlying_target": underlying_target,
                    "premium_stop_loss_pct": 25.0,
                    "rr_ratio": "1:2.0"
                }
            else: # INTRADAY_CASH
                risk_management = {
                    "segment": "EQUITY_CASH",
                    "action": f"BUY {symbol} (CASH)",
                    "entry_price": live_px,
                    "stop_loss": underlying_sl,
                    "target": underlying_target,
                    "rr_ratio": "1:2.0",
                    "anti_circuit": anti_circuit_status,
                    "square_off": "Mandatory square-off before 15:15 IST"
                }

        elif signal_direction == -1: # Bearish
            if not is_cash_segment:
                option_action_badge = f"BUY {put_strike_name} (PUT)"
                recommended_contract = put_strike_name
            intraday_action_badge = f"SELL / SHORT INTRADAY"
            
            underlying_sl = round(stop_level, 2)
            risk_amt = max(underlying_sl - live_px, live_px * 0.003)
            underlying_target = round(live_px - (risk_amt * 2.0), 2)
            
            if ignition_state == "PRE_IGNITION_SHORT":
                if not is_cash_segment:
                    option_directive_text = f"⚡ EARLY ATM PUT: BUY {put_strike_name} | Coiled at breakdown launchpad (Trigger: ₹{range_bot_val:.2f}). Target ₹{underlying_target}."
                intraday_directive_text = f"⚡ EARLY SHORT: SHORT {symbol} @ ₹{live_px:.2f} (Trigger: ₹{range_bot_val:.2f}) | SL: ₹{underlying_sl:.2f} | Target: ₹{underlying_target:.2f} (1:2 R:R)"
            else:
                if not is_cash_segment:
                    option_directive_text = f"BUY {put_strike_name} | {'Trend continuation down' if ignition_state.startswith('TREND') else 'Spot < Range Bottom'}. Target underlying ₹{underlying_target}."
                intraday_directive_text = f"SHORT {symbol} @ ₹{live_px} | SL: ₹{underlying_sl} | Target: ₹{underlying_target} (1:2 R:R) | Exit by 15:15 IST"
            
            if category == "INDEX_OPTIONS":
                risk_management = {
                    "contract_type": "WEEKLY_PUT",
                    "action": f"BUY {put_strike_name}",
                    "premium_stop_loss_pct": meta.get("max_sl_premium_pct", 45.0),
                    "premium_target_pct": meta.get("target_gain_pct", 180.0),
                    "capital_guidance": "Small capital allocation. Max 45% premium SL, 180%+ Target."
                }
            elif category == "STOCK_OPTIONS":
                risk_management = {
                    "contract_type": "MONTHLY_PUT_ATM",
                    "action": f"BUY {put_strike_name}",
                    "underlying_entry": live_px,
                    "underlying_sl": underlying_sl,
                    "underlying_target": underlying_target,
                    "premium_stop_loss_pct": 25.0,
                    "rr_ratio": "1:2.0"
                }
            else: # INTRADAY_CASH
                risk_management = {
                    "segment": "EQUITY_CASH",
                    "action": f"SHORT {symbol} (CASH INTRADAY)",
                    "entry_price": live_px,
                    "stop_loss": underlying_sl,
                    "target": underlying_target,
                    "rr_ratio": "1:2.0",
                    "anti_circuit": anti_circuit_status,
                    "square_off": "Mandatory square-off before 15:15 IST"
                }
        else:
            # Standby inside range
            underlying_sl = round(range_bot_val, 2)
            underlying_target = round(range_top_val, 2)
            risk_management = {
                "action": "HOLD CASH / NO ENTRY",
                "call_strike_watch": call_strike_name if not is_cash_segment else "-",
                "put_strike_watch": put_strike_name if not is_cash_segment else "-"
            }

        is_overextended_flag = ignition_state in ("OVEREXTENDED_RUNNER", "OVEREXTENDED_SHORT")
        if last_closed_price > range_top_val:
            move_pct_val = round(((last_closed_price - range_top_val) / range_top_val) * 100.0, 2)
        elif last_closed_price < range_bot_val:
            move_pct_val = round(((last_closed_price - range_bot_val) / range_bot_val) * 100.0, 2)
        else:
            move_pct_val = 0.0

        return {
            "symbol": symbol,
            "name": meta.get("name", symbol),
            "category": meta.get("category", "STOCK"),
            "importance": meta.get("importance", "HIGH"),
            "lot_size": meta.get("lot_size", 100),
            "last_price": round(live_px, 2),
            "vol_pace": vol_pace,
            # LuxAlgo Range Detector box, to compare with TradingView (15m, length 20, mult 1.0, ATR 500)
            "range_box": {
                "top": round(range_top_val, 2) if has_box else None,
                "bottom": round(range_bot_val, 2) if has_box else None,
                "start": str(box_start_ts) if box_start_ts is not None else None,
                "end": str(box_end_ts) if box_end_ts is not None else None,
                "live": bool(box_live),
                "atr_len_used": int(eff_atr_len),
            },
            "order_flow": order_flow_res,
            "stop_level": round(stop_level, 2) if stop_level else None,
            "is_closed_candle": True,
            "pdc": round(pdc, 2),
            "pdh": round(pdh, 2),
            "pdl": round(pdl, 2),
            "vwap": round(last_vwap, 2),
            "ema50": round(last_ema50, 2),
            "ema50_dist_pct": ema50_dist_pct,
            "above_ema50": above_ema50,
            "pct_change_pdc": pct_change_pdc,
            "day_open": _day_open,
            "rvol": rvol,
            "range_top": round(range_top_val, 2),
            "range_bottom": round(range_bot_val, 2),
            "has_range_box": bool(has_box),
            "range_mid": round(range_mid_val, 2),
            "is_coiling": is_coiling,
            "is_overextended": is_overextended_flag,
            "move_from_breakout_pct": move_pct_val,
            "ignition_state": ignition_state,
            "tier_label": tier_label,
            "confluence_score": confluence_score,
            "points_breakdown": points_breakdown,
            "signal_direction": signal_direction,
            "reason": reason,
            
            # ATR Metadata (Configured vs Effective)
            "atr_val": round(float(atr_vals[-1]), 2) if (len(atr_vals) > 0 and not np.isnan(atr_vals[-1])) else round(last_closed_price * 0.015, 2),
            "atr_len_configured": self.atr_len,
            "atr_len_effective": eff_atr_len,
            "break_window_bars": self.break_window_bars,
            "legacy_half_mode": self.legacy_half_mode,
            
            # Explicit Option & Intraday Action Fields
            "call_strike": call_strike_name,
            "put_strike": put_strike_name,
            "option_action_badge": option_action_badge,
            "intraday_action_badge": intraday_action_badge,
            "option_directive": option_directive_text,
            "intraday_directive": intraday_directive_text,
            
            "recommended_contract": recommended_contract,
            "anti_circuit_status": anti_circuit_status,
            "risk_management": risk_management,
            "timestamp_utc": get_utc_iso()
        }
