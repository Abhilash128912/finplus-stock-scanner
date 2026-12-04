"""The hourly brain: decides what to do at each hour and tells the paper broker."""
import time
import traceback
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import settings
from . import strategy
from .delta_client import DeltaClient, DeltaError, parse_expiry_from_symbol
from .paper_broker import PaperBroker

IST = ZoneInfo("Asia/Kolkata")


def in_sleep_window(hour):
    a, z = settings.SLEEP_START_HOUR, settings.SLEEP_END_HOUR
    if a == z:
        return False
    return (a <= hour or hour < z) if a > z else (a <= hour < z)


def now_ist():
    return datetime.now(IST)


class Engine:
    def __init__(self, client=None, broker=None, notifier=None):
        self.client = client or DeltaClient()
        self.broker = broker or PaperBroker()
        if notifier is None:
            from .notify import send as notifier
        self.notify = notifier
        self.last_error = None
        self.last_unrealised = 0.0
        self._last_sl_check = 0.0
        self.running = False

    # ---------- main loop ----------
    def run_forever(self):
        self.running = True
        self.broker.log_event(now_ist(), f"BOT STARTED in {settings.MODE} mode, cash={self.broker.cash:.4f} USD")
        try:
            while True:
                try:
                    self.tick(now_ist())
                    self.last_error = None
                except Exception as e:
                    self.last_error = str(e)
                    self.broker.log_event(now_ist(), f"ERROR: {e}\n{traceback.format_exc()}")
                time.sleep(settings.LOOP_SECONDS)
        finally:
            self.running = False

    def tick(self, now):
        b = self.broker
        hour, minute = now.hour, now.minute
        key = now.strftime("%Y-%m-%d ") + f"{hour:02d}"

        # 1) 17:00-17:59 -> flat and idle
        if hour == settings.SESSION_EXIT_HOUR:
            if b.positions:
                lots = b.total_lots()
                self.close_all(now, "17:00 session exit")
                self.notify("5 PM: CLOSE ALL NOW", f"Session over. Close all {lots} lots on Delta "
                            "and cancel your stop-loss order.")
            if b.state["session"]:
                b.end_session(now)
            return

        # 2) open a session if none (normally at 18:00; also if bot starts mid-session)
        if b.state["session"] is None:
            b.start_session(now)

        # 3) stop-loss watch on open positions (every STOP_LOSS_CHECK_SECONDS)
        if b.positions and time.time() - self._last_sl_check >= settings.STOP_LOSS_CHECK_SECONDS:
            self._last_sl_check = time.time()
            if self.check_stop_loss(now):
                return

        self._reminders(now)

        # 4) each hour acts only once, and only in the first few minutes
        if b.state["last_action_key"] == key or minute >= settings.ACTION_WINDOW_MINUTES:
            return
        b.state["last_action_key"] = key
        b.save()

        if hour not in settings.BUY_HOURS and hour not in settings.SELL_HOURS:
            return
        if in_sleep_window(hour):
            self._skip_alert(now, f"SKIP {hour:02d}:00 - sleep window",
                             "No buy or sell 11 PM-7 AM. Your Delta stop-loss order protects you.", loud=False)
            return b.log_event(now, "SLEEP WINDOW: no buy/sell this hour (Delta stop-loss order protects you)")

        s = b.state["session"]
        if s.get("cool_off_key") == key:          # stop-loss hit last hour -> cool-off: skip this hour
            self._skip_alert(now, "COOL-OFF: skip this hour", "Stop-loss was hit last hour. "
                             "No buy or sell now; trading resumes next hour.")
            return b.log_event(now, "COOL-OFF: stop-loss hit last hour, this hour's action skipped")

        if hour in settings.SELL_HOURS:
            self.do_sell(now)                     # sell hours always sell 50%
        else:
            if settings.WAIT_WHEN_IN_LOSS and b.positions:
                u = self.unrealised_pnl()
                if u is None:
                    self._skip_alert(now, "NO BUY this hour", "Could not get prices for your open lots.")
                    return b.log_event(now, "WAIT: could not price open lots, no buy this hour")
                if u < 0:
                    self._skip_alert(now, "WAIT - no buy this hour",
                                     f"Your lots are in loss (${u:.2f}). Do nothing.")
                    return b.log_event(now, f"WAIT: open lots in loss ({u:.4f}), no buy this hour")
            self.do_buy(now)

        self.check_stop_loss(now)

    # ---------- actions ----------
    def do_buy(self, now):
        b = self.broker
        try:
            spot, age = self.client.get_spot()
            if age > settings.STALE_PRICE_SECONDS:
                return self._no_buy(now, f"price data stale ({age:.0f}s old)")
            day_open = self.client.get_day_open(now.astimezone(timezone.utc))
        except DeltaError as e:
            return self._no_buy(now, f"API error, will retry next hour: {e}")

        session = b.state["session"]
        locked = session.get("direction") if settings.LOCK_DIRECTION_FOR_SESSION else None
        side = locked or strategy.direction(spot, day_open)
        label = 'CALL' if side == 'C' else 'PUT' if side == 'P' else 'FLAT'
        b.log_event(now, f"BUY HOUR: spot={spot} day_open={day_open} -> {label}"
                         f"{' (locked for session)' if locked else ''}")
        if side is None:
            return self._no_buy(now, "spot equals day open, no buy")
        if settings.LOCK_DIRECTION_FOR_SESSION and not locked:
            session["direction"] = side
            b.save()

        held = b.held_type()
        if held and held != side:
            self.close_all(now, "direction flipped")

        try:
            options = self.client.get_btc_options()
        except DeltaError as e:
            return self._no_buy(now, f"API error reading option chain: {e}")
        expiry = strategy.nearest_expiry(options, now.astimezone(timezone.utc))
        if expiry is None:
            return self._no_buy(now, "no valid expiry found")
        opt, reason = strategy.pick_strike(options, side, spot, expiry)
        if opt is None:
            return self._no_buy(now, f"no strike under ${settings.MAX_PREMIUM_USD}: {reason}")
        if opt["age"] > settings.STALE_PRICE_SECONDS:
            return self._no_buy(now, f"{opt['symbol']} quote stale")

        budget = strategy.buy_budget(b.cash)
        lots = strategy.lots_for_budget(budget, opt["ask"], spot)
        if lots < 1:
            return self._no_buy(now, f"budget {budget:.4f} too small for 1 lot of {opt['symbol']} @ {opt['ask']}")
        if b.buy(now, opt, lots, opt["ask"], spot):   # paper fill at ask (worst case)
            b.state["near_sl_alerted"] = False
            b.save()
            kind = "CALL" if side == "C" else "PUT"
            added = b.state.get("buys_in_position", 0) >= 2
            self.notify(f"BUY {lots} lots {kind}" + (" (ADD - SL now 25%)" if added else ""),
                        f"Buy {lots} lots {opt['symbol']} at about ${opt['ask']:.0f} (25% of cash). "
                        f"Holding {b.total_lots()} lots. Set/move your Delta stop-loss now. " + self._sl_line())

    def _no_buy(self, now, reason):
        self.broker.skip(now, reason)
        self._skip_alert(now, "NO BUY this hour", f"Reason: {reason}.")

    def do_sell(self, now):
        b = self.broker
        total = b.total_lots()
        to_sell = strategy.lots_to_sell(total)
        if to_sell == 0:
            self._skip_alert(now, "SELL HOUR - nothing to sell", "You hold no lots.")
            return b.log_event(now, "SELL HOUR: nothing held")
        b.log_event(now, f"SELL HOUR: holding {total} lots, selling {to_sell}")
        left = total - to_sell
        # oldest positions first
        for pos in sorted(list(b.positions), key=lambda p: p["opened"]):
            if to_sell <= 0:
                break
            n = min(pos["lots"], to_sell)
            price, spot = self._exit_price(now, pos["symbol"])
            if price is None:
                b.skip(now, f"no quote for {pos['symbol']}, sell skipped")
                continue
            b.sell(now, pos["symbol"], n, price, spot, "50% sell")
            to_sell -= n
        self.notify(f"SELL {total - left} of {total} lots",
                    f"Sell {total - left} lots now (50%, rounded up). {left} lots left. "
                    + (f"Reduce your Delta stop-loss order to {left} lots. " if left else
                       "Nothing left - cancel your Delta stop-loss order. ") + self._sl_line())

    def close_all(self, now, note):
        b = self.broker
        for pos in list(b.positions):
            price, spot = self._exit_price(now, pos["symbol"])
            if price is None:
                # if expiry has passed, it settles; we book at 0 to stay conservative
                exp = parse_expiry_from_symbol(pos["symbol"])
                if exp and exp <= now.astimezone(timezone.utc):
                    price, spot = 0.0, 0.0
                else:
                    b.skip(now, f"no quote to close {pos['symbol']}, will retry")
                    continue
            b.sell(now, pos["symbol"], pos["lots"], price, spot, note)

    def unrealised_pnl(self):
        """Open P&L of all positions at today's sell price (bid). None if a quote is missing."""
        total = 0.0
        for pos in self.broker.positions:
            price, _ = self._exit_price(None, pos["symbol"])
            if price is None:
                return None
            total += (price - pos["avg_price"]) * pos["lots"] * settings.LOT_SIZE_BTC
        self.last_unrealised = total
        return total

    def check_stop_loss(self, now):
        """Close all if open loss >= 50% of what was paid for the open lots. Then skip next buy."""
        b = self.broker
        s = b.state["session"]
        if not s or not b.positions:
            self.last_unrealised = 0.0
            return False
        u = self.unrealised_pnl()
        if u is None:
            return False
        cost = b.cost_of_open_lots()
        pct = b.sl_pct()
        if (u <= -settings.NEAR_SL_WARN_FRACTION * pct * cost and not strategy.stop_loss_hit(cost, u, pct)
                and not b.state.get("near_sl_alerted")):
            b.state["near_sl_alerted"] = True
            b.save()
            self.notify("NEAR STOP-LOSS", f"Open loss ${-u:.2f} = {(-u / cost):.0%} of ${cost:.2f} paid. "
                        "Check your Delta stop-loss order is in place. " + self._sl_line())
        if strategy.stop_loss_hit(cost, u, pct):
            b.log_event(now, f"STOP-LOSS HIT: open loss {u:.4f} vs paid {cost:.4f} (limit {pct:.0%})")
            lots = b.total_lots()
            self.close_all(now, "stop-loss")
            self.notify("STOP-LOSS HIT - CLOSE ALL", f"Open loss reached {pct:.0%} of ${cost:.2f} paid. "
                        f"Close all {lots} lots now if Delta's stop-loss order has not already done it. "
                        "Cool-off: next hour is skipped, then trading resumes.")
            s["sl_hits"] = s.get("sl_hits", 0) + 1
            if settings.COOL_OFF_AFTER_SL:
                nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                s["cool_off_key"] = nxt.strftime("%Y-%m-%d ") + f"{nxt.hour:02d}"
            b.save()
            return True
        return False

    def _sl_line(self):
        """Exact stop-loss to keep on Delta, added to every alert."""
        b = self.broker
        if not b.positions:
            return "STOP-LOSS: no open lots, no stop-loss order needed."
        pct, cost = b.sl_pct(), b.cost_of_open_lots()
        return (f"STOP-LOSS {pct:.0%} of ${cost:.2f} paid (max loss ${pct * cost:.2f}). "
                f"Delta stop price: {self._sl_text()}, {b.total_lots()} lots.")

    def _skip_alert(self, now, title, reason, loud=True):
        """Every skipped hour still sends a message, with the reason and the current stop-loss."""
        self.notify(title, f"{reason} {self._sl_line()}", loud=loud)

    def _sl_text(self):
        """Stop-loss trigger price per position: avg price paid x (1 - SL%). SL% = 50%, or 25% after adding."""
        pct = self.broker.sl_pct()
        parts = [f"{p['symbol']} @ ${p['avg_price'] * (1 - pct):.0f}" for p in self.broker.positions]
        return ", ".join(parts) if parts else "n/a"

    def _reminders(self, now):
        b = self.broker
        sent = b.state.setdefault("reminders_sent", {})
        day = now.strftime("%Y-%m-%d")
        for name, (h, m), title, text in (
            ("sleep", settings.PRE_SLEEP_REMINDER, "Before you sleep",
             "Make sure your stop-loss order is placed on Delta. No trades until 7 AM. {sl}"),
            ("exit", settings.PRE_EXIT_REMINDER, "10 minutes to 5 PM",
             "Get ready to close all lots at 5 PM."),
        ):
            if now.hour == h and now.minute >= m and sent.get(name) != day:
                sent[name] = day
                b.save()
                if b.positions:
                    self.notify(title, text.format(sl=self._sl_line()))

    def _exit_price(self, now, symbol):
        """Paper sell price = best bid; if no bid, mark price. None if no data."""
        try:
            q = self.client.get_option_quote(symbol)
        except DeltaError:
            return None, None
        price = q["bid"] if q["bid"] > 0 else q["mark"]
        return (price if price > 0 else None), q["spot"]
