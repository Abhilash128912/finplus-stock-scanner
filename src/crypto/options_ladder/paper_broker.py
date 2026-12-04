"""Paper account: cash, open positions, trade log. Saved to disk so a restart keeps everything."""
import csv
import json
import os
from datetime import datetime

from . import settings
from . import strategy

# scanner root = .../finplus_stock_scanner ; files go to data/options_ladder and logs/options_ladder
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
DATA_DIR = os.path.join(ROOT, "data", "options_ladder")
LOG_DIR = os.path.join(ROOT, "logs", "options_ladder")
MAX_TRADES_KEPT = 500        # recent trades kept inside the saved state (for the cloud page)
STATE_FILE = os.path.join(DATA_DIR, "state.json")
TRADES_CSV = os.path.join(LOG_DIR, "trades.csv")
SUMMARY_CSV = os.path.join(LOG_DIR, "daily_summary.csv")
EVENTS_LOG = os.path.join(LOG_DIR, "events.log")

TRADE_FIELDS = ["time_ist", "action", "type", "symbol", "strike", "lots", "price",
                "fees", "cash_left", "realised_pnl", "note"]
SUMMARY_FIELDS = ["session_date", "direction", "start_cash", "end_cash", "pnl", "trades",
                  "fees", "skipped", "sl_hits"]


class PaperBroker:
    def __init__(self, state_file=STATE_FILE, trades_csv=TRADES_CSV,
                 summary_csv=SUMMARY_CSV, events_log=EVENTS_LOG, cloud=None):
        """cloud: optional object with load() -> dict|None and save(dict). Keeps state across Render restarts."""
        self.state_file, self.trades_csv = state_file, trades_csv
        self.summary_csv, self.events_log = summary_csv, events_log
        self.cloud = cloud
        for f in (state_file, trades_csv, summary_csv, events_log):
            os.makedirs(os.path.dirname(f), exist_ok=True)
        self.state = self._load()
        self.state.setdefault("trades", [])
        self.state.setdefault("summaries", [])
        # You changed PAPER_CAPITAL_USD (e.g. to match your real balance): reset paper cash, but only when flat
        if self.state.get("capital_setting") != settings.PAPER_CAPITAL_USD and not self.state.get("positions"):
            self.state["cash"] = settings.PAPER_CAPITAL_USD
            self.state["capital_setting"] = settings.PAPER_CAPITAL_USD
            if self.state.get("session"):
                self.state["session"]["start_cash"] = settings.PAPER_CAPITAL_USD

    # ---------- state ----------
    def _load(self):
        if os.path.exists(self.state_file):
            with open(self.state_file) as f:
                return json.load(f)
        if self.cloud is not None:            # Render wiped the disk -> restore from Firebase
            try:
                saved = self.cloud.load()
                if saved:
                    return saved
            except Exception:
                pass
        return {
            "cash": settings.PAPER_CAPITAL_USD,
            "positions": [],          # list of {symbol,type,strike,lots,avg_price,opened}
            "session": None,          # {date,start_cash,realised_pnl,trades,fees,skipped,stopped}
            "last_action_key": None,  # e.g. "2026-12-04 18" so an hour never runs twice
        }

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

    @property
    def cash(self):
        return self.state["cash"]

    @property
    def positions(self):
        return self.state["positions"]

    def sl_pct(self):
        return strategy.stop_loss_pct(self.state.get("buys_in_position", 0))

    def cost_of_open_lots(self):
        return sum(p["avg_price"] * p["lots"] * settings.LOT_SIZE_BTC for p in self.positions)

    def total_lots(self):
        return sum(p["lots"] for p in self.positions)

    def held_type(self):
        types = {p["type"] for p in self.positions}
        return types.pop() if len(types) == 1 else (None if not types else "MIXED")

    # ---------- session ----------
    def start_session(self, now_ist):
        self.state["session"] = {
            "date": now_ist.strftime("%Y-%m-%d"), "start_cash": round(self.cash, 6),
            "realised_pnl": 0.0, "trades": 0, "fees": 0.0, "skipped": 0, "stopped": False,
            "direction": None, "sl_hits": 0, "cool_off_key": None,
        }
        self.log_event(now_ist, f"SESSION START cash={self.cash:.4f}")
        self.save()

    def end_session(self, now_ist):
        s = self.state["session"]
        if not s:
            return
        row = {"session_date": s["date"], "direction": s.get("direction") or "-", "start_cash": round(s["start_cash"], 4),
               "end_cash": round(self.cash, 4), "pnl": round(self.cash - s["start_cash"], 4),
               "trades": s["trades"], "fees": round(s["fees"], 4), "skipped": s["skipped"],
               "sl_hits": s.get("sl_hits", 0)}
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

    # ---------- trading ----------
    def buy(self, now_ist, option, lots, price, spot):
        cost = price * lots * settings.LOT_SIZE_BTC
        fees = strategy.fee(price, lots, spot)
        if cost + fees > self.cash + 1e-9:
            self.skip(now_ist, f"not enough cash for {lots} lots of {option['symbol']}")
            return False
        self.state["cash"] -= cost + fees
        pos = next((p for p in self.positions if p["symbol"] == option["symbol"]), None)
        if pos:
            new_lots = pos["lots"] + lots
            pos["avg_price"] = (pos["avg_price"] * pos["lots"] + price * lots) / new_lots
            pos["lots"] = new_lots
        else:
            self.positions.append({"symbol": option["symbol"], "type": option["type"],
                                   "strike": option["strike"], "lots": lots,
                                   "avg_price": price, "opened": now_ist.isoformat()})
        self.state["buys_in_position"] = self.state.get("buys_in_position", 0) + 1
        self._record(now_ist, "BUY", option["type"], option["symbol"], option["strike"],
                     lots, price, fees, -fees, "")
        return True

    def sell(self, now_ist, symbol, lots, price, spot, note=""):
        pos = next((p for p in self.positions if p["symbol"] == symbol), None)
        if not pos or lots <= 0:
            return 0.0
        lots = min(lots, pos["lots"])
        proceeds = price * lots * settings.LOT_SIZE_BTC
        fees = strategy.fee(price, lots, spot) if price > 0 else 0.0
        pnl = (price - pos["avg_price"]) * lots * settings.LOT_SIZE_BTC - fees
        self.state["cash"] += proceeds - fees
        pos["lots"] -= lots
        if pos["lots"] == 0:
            self.positions.remove(pos)
        if not self.positions:
            self.state["buys_in_position"] = 0      # flat again -> next fresh trade starts at 50%
        self._record(now_ist, "SELL", pos["type"], symbol, pos["strike"], lots, price, fees, pnl, note)
        return pnl

    def _record(self, now_ist, action, typ, symbol, strike, lots, price, fees, pnl, note):
        s = self.state["session"]
        if s:
            s["trades"] += 1
            s["fees"] += fees
            # buy fees count as realised cost; sell pnl already net of its fee
            s["realised_pnl"] += pnl
        trade = {
            "time_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"), "action": action, "type": typ,
            "symbol": symbol, "strike": strike, "lots": lots, "price": round(price, 4),
            "fees": round(fees, 6), "cash_left": round(self.cash, 4),
            "realised_pnl": round(pnl, 6), "note": note}
        _append_csv(self.trades_csv, TRADE_FIELDS, trade)
        self.state["trades"] = (self.state["trades"] + [trade])[-MAX_TRADES_KEPT:]
        self.log_event(now_ist, f"{action} {lots} x {symbol} @ {price} fees={fees:.6f} cash={self.cash:.4f} {note}")
        self.save()

    def log_event(self, now_ist, text):
        line = f"{now_ist.strftime('%Y-%m-%d %H:%M:%S')} IST  {text}"
        print(line, flush=True)
        with open(self.events_log, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def _append_csv(path, fields, row):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow(row)


def read_csv(path, last=None):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return rows[-last:] if last else rows


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
