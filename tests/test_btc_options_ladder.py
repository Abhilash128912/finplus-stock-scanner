"""BTC Options Ladder (src/crypto/options_ladder) - rules, engine flow, cloud restore, page."""
import os
import sys
import tempfile
from datetime import datetime, timezone

from src.crypto.options_ladder import strategy, settings
from src.crypto.options_ladder.engine import IST, Engine
from src.crypto.options_ladder.paper_broker import PaperBroker

EXP = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)   # 5 Dec 17:30 IST


def chain(spot=90000, prices=None):
    """Fake option chain: strikes every 200 around spot."""
    prices = prices or {}
    out = []
    for typ in ("C", "P"):
        for k in range(-5, 6):
            strike = spot + 200 * k
            ask = prices.get((typ, strike), max(20.0, 300 - 40 * (k if typ == "C" else -k)))
            out.append({"symbol": f"{typ}-BTC-{strike}-051226", "type": typ, "strike": float(strike),
                        "expiry_utc": EXP, "bid": ask * 0.95, "ask": ask, "mark": ask * 0.97,
                        "spot": spot, "age": 1})
    return out


class FakeClient:
    def __init__(self, spot=90500, day_open=90000, opts=None):
        self.spot, self.day_open = spot, day_open
        self.opts = opts or chain(90000)

    def get_spot(self):
        return self.spot, 1

    def get_day_open(self, now_utc=None):
        return self.day_open

    def get_btc_options(self):
        return self.opts

    def get_option_quote(self, symbol):
        o = next(o for o in self.opts if o["symbol"] == symbol)
        return {"bid": o["bid"], "ask": o["ask"], "mark": o["mark"], "spot": self.spot}


class Recorder:
    def __init__(self):
        self.msgs = []

    def __call__(self, title, message, loud=True):
        self.msgs.append((title, message, loud))
        return True

    def titles(self):
        return [t for t, _, _ in self.msgs]


def make_engine(cloud=None, **kw):
    d = tempfile.mkdtemp()
    broker = PaperBroker(os.path.join(d, "s.json"), os.path.join(d, "t.csv"),
                         os.path.join(d, "d.csv"), os.path.join(d, "e.log"), cloud=cloud)
    return Engine(client=FakeClient(**kw), broker=broker, notifier=Recorder())


def at(day, hour, minute=1):
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


# ---------- pure rules ----------
def test_direction():
    assert strategy.direction(101, 100) == "C"
    assert strategy.direction(99, 100) == "P"
    assert strategy.direction(100, 100) is None


def test_sizing_25pct_of_cash_left():
    assert strategy.buy_budget(100) == 25
    assert strategy.buy_budget(75) == 18.75


def test_lots_fit_budget_including_fees():
    lots = strategy.lots_for_budget(25, 300, 90000)
    cost = lots * 300 * 0.001 + strategy.fee(300, lots, 90000)
    assert lots > 0 and cost <= 25
    assert strategy.lots_for_budget(0.1, 300, 90000) == 0


def test_sell_rounding():
    assert strategy.lots_to_sell(0) == 0
    assert strategy.lots_to_sell(1) == 1
    assert strategy.lots_to_sell(5) == 3
    assert strategy.lots_to_sell(4) == 2
    assert strategy.lots_to_sell(6) == 3


def test_strike_moves_otm_when_atm_over_400():
    opts = chain(90000, {("C", 90000): 450, ("C", 90200): 410})
    o, _ = strategy.pick_strike(opts, "C", 90000, EXP)
    assert o["strike"] == 90400 and o["ask"] < 400
    opts = chain(90000, {("P", 90000): 500})
    o, _ = strategy.pick_strike(opts, "P", 90000, EXP)
    assert o["strike"] == 89800   # puts move to lower strikes


def test_strike_keeps_moving_otm_to_closest_under_400():
    # strikes every 200; ATM put and the next 3 below cost >= 400 (old limit stopped here);
    # 4th below is 390 -> pick it, not the $9 ones further out
    opts = chain(90000)
    for o in opts:
        if o["type"] != "P":
            continue
        k = round((90000 - o["strike"]) / 200)
        if 0 <= k <= 3: o["ask"], o["bid"] = 900 - 100 * k, 880 - 100 * k
        elif k == 4: o["ask"], o["bid"] = 390, 380
        elif k > 4: o["ask"], o["bid"] = 9, 8.6
    o, _ = strategy.pick_strike(opts, "P", 90000, EXP)
    assert o["strike"] == 90000 - 800 and o["ask"] == 390


def test_strike_skips_if_nothing_under_400():
    opts = chain(90000, {("C", 90000 + 200 * k): 999 for k in range(0, 6)})
    o, reason = strategy.pick_strike(opts, "C", 90000, EXP)
    assert o is None and "400" in reason


def test_in_loss_buy_hour_waits_but_sell_hour_still_sells():
    e = make_engine()
    e.tick(at(4, 18))
    lots = e.broker.total_lots()
    for o in e.client.opts:          # small loss, not near stop-loss
        o["bid"] *= 0.9; o["mark"] *= 0.9
    e.tick(at(4, 19))                # sell hour -> sells 50% (rounded up)
    assert e.broker.total_lots() == lots // 2
    left, cash = e.broker.total_lots(), e.broker.cash
    e.tick(at(4, 20))                # buy hour, still in loss -> waits
    assert e.broker.total_lots() == left and e.broker.cash == cash


def test_acts_normally_when_in_profit():
    e = make_engine()
    e.tick(at(4, 18))
    lots = e.broker.total_lots()
    for o in e.client.opts:
        o["bid"] *= 1.3; o["mark"] *= 1.3
    e.tick(at(4, 19))
    assert e.broker.total_lots() == lots // 2


def test_stop_loss_cool_off_skips_next_hour_only():
    e = make_engine()
    e.tick(at(4, 18))
    for o in e.client.opts:          # option halves -> 50% of paid lost
        o["bid"] *= 0.45; o["mark"] *= 0.45
    e._last_sl_check = 0
    e.tick(at(4, 18, 30))            # mid-hour check fires stop-loss
    assert e.broker.total_lots() == 0
    assert e.broker.state["session"]["sl_hits"] == 1
    e.client.opts = chain(90000)     # normal market again
    e.tick(at(4, 19))                # cool-off hour: skipped
    assert e.notify.titles()[-1] == "COOL-OFF: skip this hour"
    e.tick(at(4, 20))                # next buy hour: fresh buy
    assert e.broker.total_lots() > 0 and e.broker.sl_pct() == 0.50


def test_users_case_sl_right_after_2pm_add_skips_3pm_buys_at_4pm():
    e = make_engine()
    e.tick(at(4, 18))                # 6 PM first buy
    _in_profit(e)
    e.tick(at(5, 14))                # 2 PM: in profit -> adds (SL now 25%)
    assert e.broker.sl_pct() == 0.25
    e.client.opts = chain(90000)
    for o in e.client.opts:          # sharp drop right after the add
        o["bid"] *= 0.5; o["mark"] *= 0.5
    e._last_sl_check = 0
    e.tick(at(5, 14, 5))             # stop-loss hit at 2:05 PM
    assert e.broker.total_lots() == 0
    e.client.opts = chain(90000)
    e.tick(at(5, 15))                # 3 PM skipped (cool-off)
    assert e.broker.total_lots() == 0
    e.tick(at(5, 16))                # 4 PM fresh buy, 25% of cash, SL back to 50%
    assert e.broker.total_lots() > 0 and e.broker.sl_pct() == 0.50


def test_stop_loss_rule_matches_screenshot():
    # paid Rs 169.15 for 5 lots -> stop at Rs 84.58 loss
    assert not strategy.stop_loss_hit(169.15, -13.18)
    assert not strategy.stop_loss_hit(169.15, -84.0)
    assert strategy.stop_loss_hit(169.15, -84.6)
    assert not strategy.stop_loss_hit(0, -1)


# ---------- engine flow ----------
def test_green_buys_call_and_sell_hour_halves():
    e = make_engine(spot=90500, day_open=90000)
    e.tick(at(4, 18))
    assert e.broker.held_type() == "C"
    lots = e.broker.total_lots()
    assert lots > 0 and e.broker.cash < 100
    for o in e.client.opts:          # in profit, so the bot is allowed to sell
        o["bid"] *= 1.3; o["mark"] *= 1.3
    e.tick(at(4, 19))
    assert e.broker.total_lots() == lots // 2


def test_hour_runs_only_once():
    e = make_engine()
    e.tick(at(4, 18))
    n = e.broker.total_lots()
    e.tick(at(4, 18, 5))
    assert e.broker.total_lots() == n


def test_direction_locked_for_session():
    e = make_engine(spot=90500, day_open=90000)
    e.tick(at(4, 18))
    assert e.broker.held_type() == "C"
    e.client.spot = 89500            # BTC drops below open at 8 PM
    e.tick(at(4, 20))
    assert e.broker.held_type() == "C"   # still calls, no flip
    e.tick(at(5, 17))
    e.tick(at(5, 18))                # new session re-decides
    assert e.broker.state["session"]["direction"] == "P"


def test_flip_closes_calls_then_buys_puts_when_unlocked():
    settings.LOCK_DIRECTION_FOR_SESSION = False
    e = make_engine(spot=90500, day_open=90000)
    e.tick(at(4, 18))
    assert e.broker.held_type() == "C"
    for o in e.client.opts:          # in profit, so the wait rule does not block
        o["bid"] *= 1.3; o["mark"] *= 1.3
    e.client.spot = 89500
    e.tick(at(4, 20))
    assert e.broker.held_type() == "P"
    settings.LOCK_DIRECTION_FOR_SESSION = True


def test_1700_exit_closes_all_and_writes_summary():
    e = make_engine()
    e.tick(at(4, 18))
    e.tick(at(5, 17))
    assert e.broker.total_lots() == 0
    assert e.broker.state["session"] is None
    assert os.path.exists(e.broker.summary_csv)
    e.tick(at(5, 17, 30))           # still idle
    assert e.broker.state["session"] is None


class FakeCloud:
    def __init__(self):
        self.doc = None

    def load(self):
        return self.doc

    def save(self, state):
        import copy
        self.doc = copy.deepcopy(state)


def test_state_restored_from_cloud_after_render_restart():
    cloud = FakeCloud()
    e = make_engine(cloud=cloud)
    e.tick(at(4, 18))
    lots, cash = e.broker.total_lots(), e.broker.cash
    assert lots > 0 and cloud.doc["positions"]
    e2 = make_engine(cloud=cloud)          # fresh disk, same Firebase doc
    assert e2.broker.total_lots() == lots and e2.broker.cash == cash
    assert e2.broker.state["last_action_key"] == "2026-12-04 18"
    e2.tick(at(4, 18, 5))                  # must not buy the 6 PM slot twice
    assert e2.broker.total_lots() == lots


def test_page_and_status_api():
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    from src.crypto.options_ladder import service
    e = make_engine()
    e.tick(at(4, 18))
    service._engine = e
    app = FastAPI(); app.include_router(service.router)
    c = TestClient(app)
    r = c.get("/ladder"); assert r.status_code == 200 and "BTC Options Ladder" in r.text
    j = c.get("/api/ladder/status").json(); assert j["open_lots"] == e.broker.total_lots()
    service._engine = None


def test_disabled_in_test_env():
    from src.crypto.options_ladder import service
    assert service.enabled() is False and service.start() is None


def test_sleep_window_no_trades_at_night():
    from src.crypto.options_ladder.engine import in_sleep_window
    assert in_sleep_window(23) and in_sleep_window(0) and in_sleep_window(6)
    assert not in_sleep_window(7) and not in_sleep_window(22) and not in_sleep_window(18)
    e = make_engine()
    e.tick(at(4, 18))
    for o in e.client.opts:
        o["bid"] *= 1.3; o["mark"] *= 1.3
    lots = e.broker.total_lots()
    e.tick(at(4, 23))                # sell hour, but asleep
    e.tick(at(5, 0))                 # buy hour, but asleep
    assert e.broker.total_lots() == lots
    e.tick(at(5, 7))                 # 7 AM sell hour -> acts
    assert e.broker.total_lots() == lots // 2


def test_alerts_buy_sell_with_lots_and_stop_price():
    e = make_engine()
    e.tick(at(4, 18))
    title, msg, loud = e.notify.msgs[-1]
    assert title.startswith("BUY ") and "stop-loss" in msg and loud
    pos = e.broker.positions[0]
    assert f"${pos['avg_price'] * 0.5:.0f}" in msg       # SL price = 50% of entry
    for o in e.client.opts:
        o["bid"] *= 1.3; o["mark"] *= 1.3
    e.tick(at(4, 19))
    assert e.notify.titles()[-1].startswith("SELL ")


def test_near_sl_warning_once_then_sl_hit_alert():
    e = make_engine()
    e.tick(at(4, 18))
    for o in e.client.opts:          # ~45% down: near SL, not hit
        o["bid"] *= 0.55; o["mark"] *= 0.55
    e._last_sl_check = 0; e.tick(at(4, 18, 20))
    e._last_sl_check = 0; e.tick(at(4, 18, 21))
    assert e.notify.titles().count("NEAR STOP-LOSS") == 1
    for o in e.client.opts:          # now past 50%
        o["bid"] *= 0.5; o["mark"] *= 0.5
    e._last_sl_check = 0; e.tick(at(4, 18, 30))
    assert e.notify.titles()[-1] == "STOP-LOSS HIT - CLOSE ALL"


def test_reminders_before_sleep_and_before_5pm():
    e = make_engine()
    e.tick(at(4, 18))
    e.tick(at(4, 22, 55))
    assert e.notify.titles()[-1] == "Before you sleep"
    e.tick(at(4, 22, 56))
    assert e.notify.titles().count("Before you sleep") == 1
    e.tick(at(5, 16, 52))
    assert e.notify.titles()[-1] == "10 minutes to 5 PM"
    e.tick(at(5, 17))
    assert e.notify.titles()[-1] == "5 PM: CLOSE ALL NOW"


def test_sl_pct_rule():
    assert strategy.stop_loss_pct(0) == 0.50
    assert strategy.stop_loss_pct(1) == 0.50
    assert strategy.stop_loss_pct(2) == 0.25
    assert strategy.stop_loss_pct(5) == 0.25
    # screenshot example: 5 lots @398 + 2 lots @700 -> paid 3.39 USD, SL at 25% = 0.85 USD loss
    paid = 5 * 0.398 + 2 * 0.700
    assert not strategy.stop_loss_hit(paid, -0.84, 0.25)
    assert strategy.stop_loss_hit(paid, -0.85, 0.25)


def _in_profit(e, k=1.3):
    for o in e.client.opts:
        o["bid"] *= k; o["mark"] *= k


def test_second_buy_tightens_sl_to_25pct_then_resets_when_flat():
    e = make_engine()
    e.tick(at(4, 18))
    assert e.broker.sl_pct() == 0.50
    _in_profit(e)
    e.tick(at(4, 20))                    # adds on profit
    assert e.broker.state["buys_in_position"] == 2 and e.broker.sl_pct() == 0.25
    assert "SL now 25%" in e.notify.titles()[-1]
    e.tick(at(5, 17))                    # 5 PM: flat
    assert e.broker.sl_pct() == 0.50


def test_25pct_sl_fires_where_50pct_would_not():
    e = make_engine()
    e.tick(at(4, 18))
    _in_profit(e)
    e.tick(at(4, 20))
    e.client.opts = chain(90000)         # prices fall back ~30% from the add
    for o in e.client.opts:
        o["bid"] *= 0.7; o["mark"] *= 0.7
    e._last_sl_check = 0
    e.tick(at(4, 20, 30))
    assert e.broker.total_lots() == 0
    assert e.notify.titles()[-1] == "STOP-LOSS HIT - CLOSE ALL"


def test_every_hour_sends_a_message_even_when_skipped():
    e = make_engine()
    e.tick(at(4, 19))                       # sell hour, nothing held
    assert e.notify.titles()[-1] == "SELL HOUR - nothing to sell"
    e.client.spot = 90000                   # spot == open -> no buy
    e.tick(at(4, 20))
    assert e.notify.titles()[-1] == "NO BUY this hour"
    e.client.spot = 90500
    e.tick(at(4, 22))                       # buys
    for o in e.client.opts:                 # small loss
        o["bid"] *= 0.9; o["mark"] *= 0.9
    e.tick(at(4, 23))                       # sleep window
    assert e.notify.titles()[-1].startswith("SKIP 23:00")
    e.tick(at(5, 8))                        # buy hour in loss -> WAIT
    assert e.notify.titles()[-1] == "WAIT - no buy this hour"
    assert "STOP-LOSS 50%" in e.notify.msgs[-1][1]


def test_messages_show_exact_stop_loss_50_then_25():
    e = make_engine()
    e.tick(at(4, 18))
    msg = e.notify.msgs[-1][1]
    pos = e.broker.positions[0]
    paid = e.broker.cost_of_open_lots()
    assert "STOP-LOSS 50%" in msg and f"max loss ${0.5 * paid:.2f}" in msg
    assert f"@ ${pos['avg_price'] * 0.5:.0f}" in msg and f"{e.broker.total_lots()} lots" in msg
    _in_profit(e)
    e.tick(at(4, 20))                       # add -> 25%
    msg = e.notify.msgs[-1][1]
    paid = e.broker.cost_of_open_lots()
    avg = e.broker.positions[0]["avg_price"]
    assert "STOP-LOSS 25%" in msg and f"max loss ${0.25 * paid:.2f}" in msg
    assert f"@ ${avg * 0.75:.0f}" in msg
    e.tick(at(4, 21))                       # sell -> message shows lots left + stop
    assert e.notify.titles()[-1].startswith("SELL ") and "STOP-LOSS 25%" in e.notify.msgs[-1][1]


# ---------------- REAL account mode (read-only, suggestions) ----------------
class FakeAccount:
    def __init__(self, cash=7.45):
        self.cash, self.pos, self.fail = cash, [], None

    def btc_option_positions(self):
        if self.fail:
            from src.crypto.options_ladder.real_account import DeltaAccountError
            raise DeltaAccountError(self.fail)
        return [dict(p) for p in self.pos]

    def available_usd(self):
        return self.cash

    def set(self, symbol, lots, entry):
        self.pos = [{"symbol": symbol, "type": symbol[0], "strike": float(symbol.split("-")[2]),
                     "lots": lots, "avg_price": entry, "opened": "", "realized_cashflow": 0}] if lots else []


def make_real(**kw):
    from src.crypto.options_ladder import real_account
    real_account.REFRESH_SECONDS = 0
    d = tempfile.mkdtemp()
    acct = FakeAccount()
    broker = real_account.RealBroker(acct, os.path.join(d, "r.json"), os.path.join(d, "d.csv"),
                                     os.path.join(d, "e.log"))
    return Engine(client=FakeClient(**kw), broker=broker, notifier=Recorder()), acct


def test_real_buy_suggestion_uses_real_cash_and_gives_stop_price():
    e, acct = make_real()
    e.tick(at(4, 18))
    t, msg, _ = e.notify.msgs[-1]
    assert t.startswith("BUY ") and "$7.45 available" in msg
    assert "STOP-LOSS 50%" in msg and "Delta stop price" in msg
    assert e.broker.total_lots() == 0              # nothing bought by the bot - suggestion only


def test_real_fill_confirmed_then_add_moves_stop_to_25():
    e, acct = make_real()
    e.tick(at(4, 18))
    sym = e.broker.state["trades"][-1]["symbol"]
    acct.set(sym, 5, 398.0)                          # you bought 5 lots @398
    e.tick(at(4, 18, 2))
    t, msg, _ = [m for m in e.notify.msgs if m[0] == "Position now 5 lots"][-1]
    assert "STOP-LOSS 50%" in msg and "@ $199" in msg
    acct.set(sym, 7, (5 * 398 + 2 * 700) / 7)        # you added 2 lots @700
    e.tick(at(4, 20, 3))
    t, msg, _ = [m for m in e.notify.msgs if m[0] == "Position now 7 lots"][-1]
    assert "STOP-LOSS 25%" in msg and "@ $363" in msg


def test_real_sell_suggestion_is_50pct_of_real_lots_rounded_up():
    e, acct = make_real()
    e.tick(at(4, 18))
    sym = e.broker.state["trades"][-1]["symbol"]
    acct.set(sym, 5, 100.0)                          # deep in profit vs fake bid
    e.tick(at(4, 19))
    t = [x for x in e.notify.titles() if x.startswith("SELL ")][-1]
    assert t == "SELL 3 of 5 lots"


def test_real_stop_loss_alert_then_repeats_until_closed_then_cool_off():
    import time as _t
    e, acct = make_real()
    e.tick(at(4, 18))
    sym = e.broker.state["trades"][-1]["symbol"]
    acct.set(sym, 5, 900.0)                          # bid ~209 -> far past 50% loss
    e.tick(at(4, 18, 5))
    e._last_sl_check = 0; e.tick(at(4, 18, 6))
    assert "STOP-LOSS HIT - CLOSE ALL" in e.notify.titles()
    n = e.notify.titles().count("STOP-LOSS HIT - CLOSE ALL")
    e.broker.state["sl_hit_alerted_at"] = _t.time() - 301
    e._last_sl_check = 0; e.tick(at(4, 18, 12))
    assert e.notify.titles()[-1] == "STILL OPEN - CLOSE NOW"
    assert e.notify.titles().count("STOP-LOSS HIT - CLOSE ALL") == n
    acct.set(sym, 0, 0)                              # you closed it
    e.tick(at(4, 18, 15))
    assert e.notify.titles()[-1] == "Position closed"
    e.tick(at(4, 19))                                # cool-off hour
    assert e.notify.titles()[-1] == "COOL-OFF: skip this hour"


def test_real_account_read_failure_alerts_hourly():
    e, acct = make_real()
    acct.fail = "ip_not_whitelisted_for_api_key"
    import src.crypto.options_ladder.engine as eng
    calls = []
    orig = eng.time.sleep
    def stop(_):
        calls.append(1)
        if len(calls) >= 2:
            raise KeyboardInterrupt
    eng.time.sleep = stop
    try:
        e.run_forever()
    except KeyboardInterrupt:
        pass
    finally:
        eng.time.sleep = orig
    assert e.notify.titles().count("CAN'T READ YOUR DELTA ACCOUNT") == 1
    assert "ip_not_whitelisted" in e.notify.msgs[-1][1]


def test_signature_format():
    import hashlib, hmac
    from src.crypto.options_ladder.real_account import DeltaAccount
    a = DeltaAccount("k", "s")
    seen = {}
    class R:
        status_code = 200
        def json(self):
            return {"success": True, "result": []}
    def fake_get(url, headers=None, timeout=None):
        seen.update(url=url, headers=headers)
        return R()
    a.session.get = fake_get
    a._get("/v2/positions/margined")
    h = seen["headers"]
    exp = hmac.new(b"s", ("GET" + h["timestamp"] + "/v2/positions/margined").encode(), hashlib.sha256).hexdigest()
    assert h["signature"] == exp and h["api-key"] == "k" and "User-Agent" in h


def test_capital_change_resets_paper_cash_only_when_flat():
    import copy
    cloud = FakeCloud()
    e = make_engine(cloud=cloud)
    assert e.broker.cash == settings.PAPER_CAPITAL_USD
    e.tick(at(4, 18))                          # holding lots
    old = settings.PAPER_CAPITAL_USD
    settings.PAPER_CAPITAL_USD = 50.0
    try:
        e2 = make_engine(cloud=cloud)          # restart with new setting while holding -> no reset
        assert e2.broker.cash != 50.0
        state = copy.deepcopy(cloud.doc); state["positions"] = []
        cloud.doc = state
        e3 = make_engine(cloud=cloud)          # flat -> reset
        assert e3.broker.cash == 50.0
    finally:
        settings.PAPER_CAPITAL_USD = old


def test_1700_exit_retries_when_a_quote_is_missing():
    e = make_engine()
    e.tick(at(4, 18))
    assert e.broker.total_lots() > 0
    real_quote = e.client.get_option_quote

    def no_quote(symbol):
        from src.crypto.options_ladder.delta_client import DeltaError
        raise DeltaError("timeout")
    e.client.get_option_quote = no_quote
    e.tick(at(5, 17, 0))
    assert e.broker.total_lots() > 0 and e.broker.state["session"] is not None   # not ended while holding
    e.client.get_option_quote = real_quote
    e.tick(at(5, 17, 1))
    assert e.broker.total_lots() == 0 and e.broker.state["session"] is None
    assert e.notify.titles().count("5 PM: CLOSE ALL NOW") == 1


def test_page_and_status_do_not_crash_when_delta_refuses_key():
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    from src.crypto.options_ladder import service
    e, acct = make_real()
    e.tick(at(4, 18))
    acct.fail = "ip_not_whitelisted_for_api_key"
    service._engine = e
    app = FastAPI(); app.include_router(service.router)
    c = TestClient(app)
    r = c.get("/ladder"); assert r.status_code == 200 and "ip_not_whitelisted" in r.text
    j = c.get("/api/ladder/status").json(); assert "ip_not_whitelisted" in j["account_error"]
    service._engine = None


def test_still_open_repeats_are_not_identical_text():
    e, acct = make_real()
    e.tick(at(4, 18))
    acct.set("C-BTC-90200-051226", 3, 300)
    e.tick(at(4, 18, 2))
    for o in e.client.opts:
        o["bid"], o["ask"] = 10.0, 11.0
    from src.crypto.options_ladder import engine as eng
    t = [1000.0]
    orig = eng.time.time
    eng.time.time = lambda: t[0]
    try:
        e._last_sl_check = 0
        e.tick(at(4, 18, 20))
        t[0] += 400; e._last_sl_check = 0
        e.tick(at(4, 18, 27))
        t[0] += 400; e._last_sl_check = 0
        e.tick(at(4, 18, 34))
    finally:
        eng.time.time = orig
    repeats = [m for ti, m, _ in e.notify.msgs if ti == "STILL OPEN - CLOSE NOW"]
    assert len(repeats) == 2 and repeats[0] != repeats[1]
