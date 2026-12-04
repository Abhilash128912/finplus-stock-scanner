"""Pure trading rules. No network, no files - easy to test."""
import math
from datetime import timedelta

from . import settings


def direction(spot, day_open):
    """'C' for green (buy calls), 'P' for red (buy puts), None if equal."""
    if spot > day_open:
        return "C"
    if spot < day_open:
        return "P"
    return None


def buy_budget(cash_left):
    return max(0.0, cash_left * settings.BUY_PCT_OF_CASH)


def lots_for_budget(budget, premium, spot):
    """How many lots fit. Cost of 1 lot = premium x 0.001 BTC (+ fee)."""
    if premium <= 0:
        return 0
    cost_per_lot = premium * settings.LOT_SIZE_BTC
    lots = math.floor(budget / cost_per_lot)
    # make sure fees also fit
    while lots > 0 and lots * cost_per_lot + fee(premium, lots, spot) > budget:
        lots -= 1
    return lots


def lots_to_sell(total_lots):
    """50% of lots held, rounded UP: 5 -> 3, 4 -> 2, 1 -> 1."""
    if total_lots <= 0:
        return 0
    return min(total_lots, math.ceil(total_lots * settings.SELL_PCT_OF_LOTS))


def fee(premium, lots, spot):
    """Paper fee estimate incl. GST. Capped at a % of premium."""
    qty_btc = lots * settings.LOT_SIZE_BTC
    premium_value = premium * qty_btc
    notional = (spot or 0) * qty_btc
    by_notional = notional * settings.FEE_RATE_OF_NOTIONAL
    cap = premium_value * settings.FEE_CAP_PCT_OF_PREMIUM
    raw = min(by_notional, cap) if by_notional > 0 else cap
    return round(raw * (1 + settings.GST_RATE), 6)


def nearest_expiry(options, now_utc):
    """Earliest expiry with at least MIN_MINUTES_TO_EXPIRY left."""
    cutoff = now_utc + timedelta(minutes=settings.MIN_MINUTES_TO_EXPIRY)
    expiries = sorted({o["expiry_utc"] for o in options if o["expiry_utc"] > cutoff})
    return expiries[0] if expiries else None


def pick_strike(options, opt_type, spot, expiry):
    """
    Start at the strike closest to spot (ATM), then move out-of-the-money
    (higher strike for calls, lower for puts) up to MAX_STRIKES_FROM_ATM steps.
    Take the first one whose ask < MAX_PREMIUM_USD and spread is OK.
    Returns (option, reason). option is None if nothing qualifies.
    """
    chain = [o for o in options if o["type"] == opt_type and o["expiry_utc"] == expiry]
    if not chain:
        return None, "no contracts for this expiry"
    chain.sort(key=lambda o: o["strike"])
    atm_idx = min(range(len(chain)), key=lambda i: abs(chain[i]["strike"] - spot))
    step = 1 if opt_type == "C" else -1
    reasons = []
    for k in range(settings.MAX_STRIKES_FROM_ATM + 1):
        i = atm_idx + step * k
        if i < 0 or i >= len(chain):
            break
        o = chain[i]
        if o["ask"] <= 0 or o["bid"] <= 0:
            reasons.append(f"{o['symbol']}: no bid/ask")
            continue
        if o["ask"] >= settings.MAX_PREMIUM_USD:
            reasons.append(f"{o['symbol']}: ask {o['ask']} >= {settings.MAX_PREMIUM_USD}")
            continue
        mid = (o["ask"] + o["bid"]) / 2
        if (o["ask"] - o["bid"]) / mid > settings.MAX_SPREAD_PCT:
            reasons.append(f"{o['symbol']}: spread too wide ({o['bid']}/{o['ask']})")
            continue
        return o, "ok"
    if len(reasons) > 4:                  # keep the phone message short
        reasons = reasons[:2] + [f"... {len(reasons) - 3} more ..."] + reasons[-1:]
    return None, "; ".join(reasons) or "no strike found"


def stop_loss_pct(buys_in_position):
    """50% for a single buy; 25% once lots have been added (2nd buy onwards)."""
    return settings.ADDED_POSITION_STOP_LOSS_PCT if buys_in_position >= 2 else settings.POSITION_STOP_LOSS_PCT


def stop_loss_hit(cost_of_open_lots, open_pnl, pct=None):
    """Hit when open loss >= pct (default 50%) of the money paid for the lots still held."""
    pct = settings.POSITION_STOP_LOSS_PCT if pct is None else pct
    return cost_of_open_lots > 0 and open_pnl <= -pct * cost_of_open_lots
