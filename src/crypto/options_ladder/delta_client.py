"""Read-only connection to Delta Exchange India public market data (no API key needed)."""
import time
from datetime import datetime, timezone

import requests

from . import settings


class DeltaError(Exception):
    pass


class DeltaClient:
    def __init__(self, base_url=None, timeout=None):
        self.base_url = (base_url or settings.API_BASE_URL).rstrip("/")
        self.timeout = timeout or settings.API_TIMEOUT_SECONDS
        self.session = requests.Session()

    def _get(self, path, params=None):
        try:
            r = self.session.get(self.base_url + path, params=params, timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
        except Exception as e:  # network, HTTP or JSON error
            raise DeltaError(f"GET {path} failed: {e}") from e
        if isinstance(data, dict) and data.get("success") is False:
            raise DeltaError(f"GET {path} returned error: {data.get('error')}")
        return data.get("result", data)

    # ---------- spot / direction ----------
    def get_ticker(self, symbol):
        return self._get(f"/v2/tickers/{symbol}")

    def get_spot(self):
        """Returns (price, age_seconds)."""
        t = self.get_ticker(settings.DIRECTION_SYMBOL)
        price = float(t.get("spot_price") or t.get("mark_price") or t.get("close"))
        age = _age_seconds(t.get("timestamp"))
        return price, age

    def get_day_open(self, now_utc=None):
        """Open price of today's daily candle (starts 00:00 UTC = 05:30 IST)."""
        now_utc = now_utc or datetime.now(timezone.utc)
        day_start = now_utc.replace(hour=settings.DAY_OPEN_UTC_HOUR, minute=0, second=0, microsecond=0)
        if day_start > now_utc:
            day_start = day_start - _one_day()
        start = int(day_start.timestamp())
        candles = self._get("/v2/history/candles", {
            "resolution": "1h", "symbol": settings.DIRECTION_SYMBOL,
            "start": start, "end": start + 3600,
        })
        if not candles:
            raise DeltaError("No candle returned for today's open")
        first = sorted(candles, key=lambda c: c["time"])[0]
        return float(first["open"])

    # ---------- options ----------
    def get_btc_options(self):
        """All live BTC call + put tickers, simplified."""
        rows = self._get("/v2/tickers", {
            "contract_types": "call_options,put_options",
            "underlying_asset_symbols": "BTC",
        })
        out = []
        for t in rows:
            q = t.get("quotes") or {}
            sym = t.get("symbol", "")
            expiry = parse_expiry_from_symbol(sym)
            if expiry is None:
                continue
            out.append({
                "symbol": sym,
                "type": "C" if t.get("contract_type") == "call_options" or sym.startswith("C-") else "P",
                "strike": float(t.get("strike_price") or sym.split("-")[2]),
                "expiry_utc": expiry,
                "bid": _f(q.get("best_bid")),
                "ask": _f(q.get("best_ask")),
                "mark": _f(t.get("mark_price")),
                "spot": _f(t.get("spot_price")),
                "age": _age_seconds(t.get("timestamp")),
            })
        return out

    def get_option_quote(self, symbol):
        t = self.get_ticker(symbol)
        q = t.get("quotes") or {}
        return {"bid": _f(q.get("best_bid")), "ask": _f(q.get("best_ask")),
                "mark": _f(t.get("mark_price")), "spot": _f(t.get("spot_price"))}


def parse_expiry_from_symbol(symbol):
    """C-BTC-90000-051226 -> 05 Dec 2026 12:00 UTC (17:30 IST daily settlement)."""
    try:
        parts = symbol.split("-")
        if len(parts) != 4 or parts[0] not in ("C", "P"):
            return None
        d = parts[3]
        return datetime(2000 + int(d[4:6]), int(d[2:4]), int(d[0:2]), 12, 0, tzinfo=timezone.utc)
    except Exception:
        return None


def _f(x):
    try:
        return float(x) if x not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _one_day():
    from datetime import timedelta
    return timedelta(days=1)


def _age_seconds(ts):
    """Delta timestamps are in microseconds."""
    if not ts:
        return 0.0
    ts = float(ts)
    if ts > 1e14:
        ts /= 1e6
    elif ts > 1e11:
        ts /= 1e3
    return max(0.0, time.time() - ts)
