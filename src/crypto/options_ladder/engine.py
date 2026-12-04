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
        self._last_read_alert = 0.0

    # ---------- main loop ----------
    def run_forever(self):
        self.running = True
        try:
            mode = "REAL account" if getattr(self.broker, "is_real", False) else settings.MODE
            self.broker.log_event(now_ist(), f"BOT STARTED in {mode} mode, cash={self.broker.cash:.4f} USD")
        except Exception as e:                       # e.g. Delta refuses the key: keep running, alert below
            self.broker.log_event(now_ist(), f"BOT STARTED, account not readable yet: {e}")
        try:
            while True:
                try:
                    self.tick(now_ist())
                    self.last_error = None
                except Exception as e:
                    self.last_error = str(e)
                    self.broker.log_event(now_ist(), f"ERROR: {e}\n{traceback.format_exc()}")
                    if getattr(self.broker, "is_real", False) and time.time() - self._last_read_alert > 3600:
                        self._last_read_alert = time.time()
                        self.notify("CAN'T READ YOUR DELTA ACCOUNT",
                                    f"{e}. No suggestions until this is fixed. Watch your position yourself.")
                time.sleep(settings.LOOP_SECONDS)
        finally:
            self.running = False

    def tick(self, now):
        b = self.broker
        hour, minute = now.hour, now.minute
        key = now.strftime("%Y-%m-%d ") + f"{hour:02d}"

        # 1) 17:00-17:59 -> flat and idle
        if hour == settings.SESSION_EXIT_HOUR:
            day = now.strftime("%Y-%m-%d")
            real = getattr(b, "is_real", False)
            if b.positions and b.state.get("exit_alerted_date") != day:
                b.state["exit_alerted_date"] = day
                lots = b.total_lots()
                self.close_all(now, "17:00 session exit")
                self.notify("5 PM: CLOSE ALL NOW", f"Session over. Close all {lots} lots on Delta "
                            "and cancel your stop-loss order.")
            elif b.positions and not real:
                self.close_all(now, "17:00 session exit (retry)")   # a quote was missing: keep trying
            # paper: end the session only once flat, so no lot is carried into the next session unseen
            if b.state["session"] and (real or not b.positions or minute >= 59):
                b.end_session(now)
            return

        # 2) open a session if none (normally at 18:00; also if bot starts mid-session)
        if b.state["session"] is None:
            b.start_session(now)

        self._confirm_real_changes(now)           # real account: you bought/sold -> confirm exact stop-loss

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
            if getattr(b, "is_real", False):
                added = b.total_lots() > 0
                after = b.total_lots() + lots
                self.notify(f"BUY {lots} lots {kind}" + (" (ADD - SL becomes 25%)" if added else ""),
                            f"Buy {lots} lots {opt['symbol']} at about ${opt['ask']:.0f} (25% of your "
                            f"${b.cash:.2f} available). You will hold {after} lots. "
                            + self._sl_line_after_buy(opt, lots, added)
                            + " I'll confirm the exact stop once Delta shows your fill.")
            else:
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
                       "Nothing left - cancel your Delta stop-loss order. ")
                    + (self._sl_line(lots=left) if getattr(b, "is_real", False) else self._sl_line()))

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
        if strategy.stop_loss_hit(cost, u, pct) and getattr(b, "is_real", False):
            last = b.state.get("sl_hit_alerted_at")
            if last:
                if time.time() - last >= 300:
                    b.state["sl_hit_alerted_at"] = time.time()
                    b.save()
                    # time in the text: the Journal drops a repeat of the same text within 30 min
                    self.notify("STILL OPEN - CLOSE NOW", f"{now:%H:%M} IST: stop-loss was hit and you still hold "
                                f"{b.total_lots()} lots. Close them on Delta now. " + self._sl_line())
                return True
            b.state["sl_hit_alerted_at"] = time.time()
            b.log_event(now, f"STOP-LOSS HIT (real): open loss {u:.4f} vs paid {cost:.4f} (limit {pct:.0%})")
            self.notify("STOP-LOSS HIT - CLOSE ALL", f"Open loss ${-u:.2f} reached {pct:.0%} of ${cost:.2f} paid. "
                        f"Close all {b.total_lots()} lots on Delta NOW. Cool-off: next hour is skipped.")
            s["sl_hits"] = s.get("sl_hits", 0) + 1
            if settings.COOL_OFF_AFTER_SL:
                nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                s["cool_off_key"] = nxt.strftime("%Y-%m-%d ") + f"{nxt.hour:02d}"
            b.save()
            return True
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

    def _sl_line(self, lots=None):
        """Exact stop-loss to keep on Delta, added to every alert. lots: override (e.g. lots left after a sell)."""
        b = self.broker
        lots = b.total_lots() if lots is None else lots
        if not b.positions or lots <= 0:
            return "STOP-LOSS: no open lots, no stop-loss order needed."
        pct = b.sl_pct()
        avg = sum(p["avg_price"] * p["lots"] for p in b.positions) / max(1, b.total_lots())
        cost = avg * lots * settings.LOT_SIZE_BTC
        return (f"STOP-LOSS {pct:.0%} of ${cost:.2f} paid (max loss ${pct * cost:.2f}). "
                f"Delta stop price: {self._sl_text()}, {lots} lots.")

    def _sl_line_after_buy(self, opt, lots, added):
        """Real mode: the stop-loss you should set once this buy fills (estimated at the ask)."""
        b = self.broker
        pct = settings.ADDED_POSITION_STOP_LOSS_PCT if added else settings.POSITION_STOP_LOSS_PCT
        same = [p for p in b.positions if p["symbol"] == opt["symbol"]]
        old_lots = sum(p["lots"] for p in same)
        old_cost = sum(p["avg_price"] * p["lots"] for p in same)
        avg = (old_cost + opt["ask"] * lots) / (old_lots + lots)
        cost = b.cost_of_open_lots() + opt["ask"] * lots * settings.LOT_SIZE_BTC
        extra = ""
        others = [p for p in b.positions if p["symbol"] != opt["symbol"]]
        if others:
            extra = " Other lots: " + ", ".join(f"{p['symbol']} @ ${p['avg_price'] * (1 - pct):.0f}" for p in others) + "."
        return (f"STOP-LOSS {pct:.0%} of ${cost:.2f} paid (max loss ${pct * cost:.2f}). "
                f"Delta stop price: {opt['symbol']} @ ${avg * (1 - pct):.0f}, {old_lots + lots} lots.{extra}")

    def _confirm_real_changes(self, now):
        """When your real lot count changes on Delta, confirm the new exact stop-loss."""
        b = self.broker
        if not getattr(b, "is_real", False):
            return
        b.refresh()
        if b.state.get("real_lots_confirmed") == b.state.get("real_last_lots"):
            return
        prev = b.state.get("real_lots_confirmed")
        b.state["real_lots_confirmed"] = b.state.get("real_last_lots")
        b.save()
        if prev is None:
            return                                  # first look at the account: nothing to confirm
        if b.total_lots() == 0:
            self.notify("Position closed", "Delta shows no BTC option lots. Cancel any leftover stop-loss order.")
        else:
            self.notify(f"Position now {b.total_lots()} lots",
                        "Delta shows your new position. Set your Delta stop-loss to exactly this: " + self._sl_line())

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
