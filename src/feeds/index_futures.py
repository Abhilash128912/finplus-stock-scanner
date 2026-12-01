"""
FinPlus+ Scanner - index candles and trend from near-month index FUTURES.

Why futures: an index itself has no traded volume and the broker's history service may not serve
index candles. The near-month future trades the same moves with real volume and real broker candles.

- Tradable indices (NIFTY, SENSEX): candles = futures candles shifted by the live basis (future - spot),
  so levels are in spot terms (strikes and stops stay correct), with the future's real volume.
- Confirmation indices (BANKNIFTY, FINNIFTY, MIDCPNIFTY): trend only, never traded.
  Trend = futures 15m close vs its day VWAP and 50 EMA.
Futures are stored under keys like "NIFTY_FUT_58875" so a contract roll never mixes two contracts.
"""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from src.utils.time_and_logger import setup_logger

logger = setup_logger("IndexFutures")

TRADE_INDICES = ("NIFTY", "SENSEX")
CONFIRM_INDICES = ("BANKNIFTY", "FINNIFTY", "MIDCPNIFTY")
MAX_BASIS_PCT = 3.0  # a bigger gap means a wrong code or contract: don't use it


class IndexFutures:
    def __init__(self, option_provider, live_feed, candle_store):
        self.provider = option_provider
        self.feed = live_feed
        self.candle_store = candle_store
        self.keys: Dict[str, str] = {}      # index -> futures key (e.g. NIFTY_FUT_58875)
        self._date: Optional[str] = None

    def refresh_contracts(self) -> Dict[str, str]:
        """Picks the near-month future for each index once a day and registers its scrip code."""
        today = datetime.date.today().isoformat()
        if self._date == today and self.keys:
            return self.keys
        keys = {}
        for idx in TRADE_INDICES + CONFIRM_INDICES:
            try:
                c = self.provider.near_month_future(idx) if self.provider else None
            except Exception as e:
                logger.warning("Futures lookup failed for %s: %s", idx, e)
                c = None
            if not c:
                continue
            key = f"{idx}_FUT_{c['security_id']}"
            self.feed.scrip_registry[key] = c["scrip_code"]
            keys[idx] = key
        self.keys, self._date = keys, today
        logger.info("Index futures in use: %s", {k: v for k, v in keys.items()})
        return keys

    def check_codes(self, quotes: Dict[str, Dict[str, Any]]) -> Dict[str, Optional[float]]:
        """Daily sanity log: spot vs futures gap per index. A big gap means a wrong spot code."""
        out: Dict[str, Optional[float]] = {}
        for idx, key in self.keys.items():
            spot = (quotes.get(idx) or {}).get("ltp")
            fut = (quotes.get(key) or {}).get("ltp")
            gap = round((float(fut) - float(spot)) / float(spot) * 100.0, 2) if spot and fut else None
            out[idx] = gap
            if gap is None:
                logger.info("Index code check %s: spot or futures price missing", idx)
            elif abs(gap) > MAX_BASIS_PCT:
                logger.warning("Index code check %s: futures %.2f vs spot %.2f (%.2f%%) - SPOT CODE LOOKS WRONG", idx, fut, spot, gap)
            else:
                logger.info("Index code check %s OK: futures-spot gap %.2f%%", idx, gap)
        return out

    def all_keys(self) -> List[str]:
        return list(self.refresh_contracts().values())

    def futures_df(self, idx: str, limit: int = 600) -> pd.DataFrame:
        key = self.keys.get(idx)
        return self.candle_store.get_candles_as_dataframe(key, "15m", limit=limit) if key else pd.DataFrame()

    def spot_equivalent_df(self, idx: str, spot_ltp: Optional[float], fut_ltp: Optional[float]) -> pd.DataFrame:
        """Futures candles shifted by the current basis, in spot terms. Empty if unusable."""
        df = self.futures_df(idx)
        if df.empty or not spot_ltp or not fut_ltp:
            return pd.DataFrame()
        basis = float(fut_ltp) - float(spot_ltp)
        if abs(basis) / float(spot_ltp) * 100.0 > MAX_BASIS_PCT:
            logger.warning("%s: futures %.2f vs spot %.2f differ > %.1f%% - check codes; using spot bars",
                           idx, fut_ltp, spot_ltp, MAX_BASIS_PCT)
            return pd.DataFrame()
        out = df.copy()
        for col in ("Open", "High", "Low", "Close"):
            out[col] = out[col] - basis
        out.attrs["data_source"] = "INDEX_FUTURES"
        return out

    def trend(self, idx: str) -> int:
        """+1 bullish (above day VWAP and 50 EMA), -1 bearish (below both), 0 mixed / no data."""
        df = self.futures_df(idx, limit=300)
        if len(df) < 55:
            return 0
        close = float(df["Close"].iloc[-1])
        ema50 = float(df["Close"].ewm(span=50, adjust=False).mean().iloc[-1])
        day = df[df.index.date == df.index[-1].date()]
        tp = (day["High"] + day["Low"] + day["Close"]) / 3.0
        vol = day["Volume"].replace(0, 1)
        vwap = float((tp * vol).sum() / vol.sum())
        if close > vwap and close > ema50:
            return 1
        if close < vwap and close < ema50:
            return -1
        return 0

    def confirmation(self, direction: int) -> Dict[str, Any]:
        """How BANKNIFTY / FINNIFTY / MIDCPNIFTY agree with a NIFTY/SENSEX trade direction."""
        trends = {idx: self.trend(idx) for idx in CONFIRM_INDICES}
        agree = sum(1 for t in trends.values() if t == direction)
        against = sum(1 for t in trends.values() if t == -direction)
        return {"trends": trends, "agree": agree, "against": against}
