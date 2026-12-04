"""
REAL mode: watches your actual Delta India account (read-only API key) instead of a paper book.

The bot never places orders. buy()/sell() here only record the SUGGESTION that was sent to your phone;
your real lots, entry price and cash are re-read from Delta every few seconds.
It has the same methods as PaperBroker, so the engine's rules and alerts work unchanged.
"""
import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlencode

import requests

from . import settings, strategy
from .paper_broker import (EVENTS_LOG, MAX_TRADES_KEPT, STATE_FILE, SUMMARY_CSV, SUMMARY_FIELDS,
                           _append_csv)

REFRESH_SECONDS = 10


class DeltaAccountError(Exception):
    pass


class DeltaAccount:
    """Signed, read-only calls to Delta India."""

    def __init__(self, api_key, api_secret, base_url=None, timeout=None):
        self.key, self.secret = api_key, api_secret
        self.base = (base_url or settings.API_BASE_URL).rstrip("/")
        self.timeout = timeout or settings.API_TIMEOUT_SECONDS
        self.session = requests.Session()

    def _get(self, path, params=None):
        query = ("?" + urlencode(params)) if params else ""
        ts = str(int(time.time()))
        sig = hmac.new(self.secret.encode(), ("GET" + ts + path + query).encode(), hashlib.sha256).hexdigest()
        headers = {"api-key": self.key, "timestamp": ts, "signature": sig,
                   "User-Agent": "finplus-btc-ladder", "Content-Type": "application/json"}
        try:
            r = self.session.get(self.base + path + query, headers=headers, timeout=self.timeout)
            data = r.json()
        except Exception as e:
            raise DeltaAccountError(f"Delta account request failed: {e}") from e
        if r.status_code != 200 or (isinstance(data, dict) and data.get("success") is False):
            err = data.get("error") if isinstance(data, dict) else data
            raise DeltaAccountError(f"Delta refused {path}: {err}")
        return data.get("result", data)

    def btc_option_positions(self):
        rows = self._get("/v2/positions/margined")
        out = []
        for p in rows or []:
            sym = p.get("product_symbol") or (p.get("product") or {}).get("symbol", "")
            size = int(float(p.get("size") or 0))
            if size <= 0 or not (sym.startswith("C-BTC-") or sym.startswith("P-BTC-")):
                continue                    # only long BTC options are part of the ladder
            out.append({"symbol": sym, "type": sym[0], "strike": float(sym.split("-")[2]),
                        "lots": size, "avg_price": float(p.get("entry_price") or 0),
                        "opened": p.get("created_at") or "",
                        "realized_cashflow": float(p.get("realized_cashflow") or 0)})
        return out

    def available_usd(self):
        rows = self._get("/v2/wallet/balances")
        for b in rows or []:
            if (b.get("asset_symbol") or "").upper() in ("USD", "USDT"):
                return float(b.get("available_balance") or b.get("balance") or 0)
        return 0.0


class RealBroker:
    """Same interface as PaperBroker, but positions and cash come from your real Delta account."""

    is_real = True

    def __init__(self, account, state_file=STATE_FILE.replace("state.json", "real_state.json"),
                 summary_csv=SUMMARY_CSV, events_log=EVENTS_LOG, cloud=None):
        self.account, self.cloud = account, cloud
        self.state_file, self.summary_csv, self.events_log = state_file, summary_csv, events_log
        for f in (state_file, summary_csv, events_log):
            os.makedirs(os.path.dirname(f), exist_ok=True)
        self.state = self._load()
        for k, v in (("trades", []), ("summaries", []), ("buys_in_position", 0), ("real_last_lots", 0)):
            self.state.setdefault(k, v)
        self._positions, self._cash, self._last_refresh = [], 0.0, 0.0
        self.read_error = None

    # ---------- state (same as paper) ----------
    def _load(self):
        if os.path.exists(self.state_file):
            with open(self.state_file) as f:
                return json.load(f)
        if self.cloud is not None:
            try:
                saved = self.cloud.load()
                if saved:
                    return saved
            except Exception:
                pass
        return {"session": None, "last_action_key": None}

    def save(self):
        tmp = self.state_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f, indent=2, default=str)
        os.replace(tmp, self.state_file)
        if self.cloud is not None:
            try:
                self.cloud.save(self.state)
            except Exception:
                pass

    # ---------- live account ----------
    def refresh(self, force=False):
        if not force and time.time() - self._last_refresh < REFRESH_SECONDS:
            return
        try:
            positions = self.account.btc_option_positions()
            cash = self.account.available_usd()
        except DeltaAccountError as e:
            self.read_error = str(e)
            raise
        self.read_error = None
        self._positions, self._cash, self._last_refresh = positions, cash, time.time()
        if "real_lots_confirmed" not in self.state:          # first look at the account: nothing to confirm
            self.state["real_lots_confirmed"] = sum(p["lots"] for p in positions)
            self.state["real_last_lots"] = self.state["real_lots_confirmed"]
            self.state["buys_in_position"] = 1 if self.state["real_last_lots"] else 0
        # Count buys from how your real lot count changes: first lots = buy 1, more lots = an add.
        total, prev = sum(p["lots"] for p in positions), self.state.get("real_last_lots", 0)
        if total != prev:
            if total == 0:
                self.state["buys_in_position"] = 0
                self.state["near_sl_alerted"] = False
                self.state["sl_hit_alerted_at"] = None
            elif prev == 0:
                self.state["buys_in_position"] = 1
                self.state["near_sl_alerted"] = False
            elif total > prev:
                self.state["buys_in_position"] = self.state.get("buys_in_position", 1) + 1
                self.state["near_sl_alerted"] = False
            self.state["real_last_lots"] = total
            self.save()

    @property
    def positions(self):
        self.refresh()
        return self._positions

    @property
    def cash(self):
        self.refresh()
        return self._cash

    def total_lots(self):
        return sum(p["lots"] for p in self.positions)

    def held_type(self):
        types = {p["type"] for p in self.positions}
        return types.pop() if len(types) == 1 else (None if not types else "MIXED")

    def sl_pct(self):
        return strategy.stop_loss_pct(self.state.get("buys_in_position", 0))

    def cost_of_open_lots(self):
        return sum(p["avg_price"] * p["lots"] * settings.LOT_SIZE_BTC for p in self.positions)

    # ---------- session ----------
    def start_session(self, now_ist):
        self.state["session"] = {"date": now_ist.strftime("%Y-%m-%d"), "start_cash": round(self.cash, 6),
                                 "realised_pnl": 0.0, "trades": 0, "fees": 0.0, "skipped": 0,
                                 "stopped": False, "direction": None, "sl_hits": 0, "cool_off_key": None}
        self.log_event(now_ist, f"SESSION START (REAL account) available=${self._cash:.4f}")
        self.save()

    def end_session(self, now_ist):
        s = self.state["session"]
        if not s:
            return
        row = {"session_date": s["date"], "direction": s.get("direction") or "-",
               "start_cash": round(s["start_cash"], 4), "end_cash": round(self.cash, 4),
               "pnl": round(self.cash - s["start_cash"], 4), "trades": s["trades"], "fees": 0,
               "skipped": s["skipped"], "sl_hits": s.get("sl_hits", 0)}
        _append_csv(self.summary_csv, SUMMARY_FIELDS, row)
        self.state["summaries"].append(row)
        self.log_event(now_ist, f"SESSION END {row}")
        self.state["session"] = None
        self.save()

    def skip(self, now_ist, reason):
        if self.state["session"]:
            self.state["session"]["skipped"] += 1
        self.log_event(now_ist, f"SKIP: {reason}")
        self.save()

    # ---------- suggestions (no orders are placed) ----------
    def buy(self, now_ist, option, lots, price, spot):
        self._suggest(now_ist, "SUGGEST BUY", option["type"], option["symbol"], lots, price)
        return True

    def sell(self, now_ist, symbol, lots, price, spot, note=""):
        typ = symbol[0] if symbol else ""
        self._suggest(now_ist, "SUGGEST SELL", typ, symbol, lots, price, note)
        return 0.0

    def _suggest(self, now_ist, action, typ, symbol, lots, price, note=""):
        if self.state["session"]:
            self.state["session"]["trades"] += 1
        row = {"time_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"), "action": action, "type": typ,
               "symbol": symbol, "strike": "", "lots": lots, "price": round(price or 0, 4), "fees": 0,
               "cash_left": round(self._cash, 4), "realised_pnl": 0, "note": note}
        self.state["trades"] = (self.state["trades"] + [row])[-MAX_TRADES_KEPT:]
        self.log_event(now_ist, f"{action} {lots} x {symbol} @ ~{price} {note}")
        self.save()

    def log_event(self, now_ist, text):
        line = f"{now_ist.strftime('%Y-%m-%d %H:%M:%S')} IST  {text}"
        print(line, flush=True)
        with open(self.events_log, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def account_from_env():
    key = os.getenv("LADDER_DELTA_API_KEY", "").strip()
    secret = os.getenv("LADDER_DELTA_API_SECRET", "").strip()
    return DeltaAccount(key, secret) if key and secret else None
