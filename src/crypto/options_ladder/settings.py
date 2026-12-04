"""
All the numbers you may want to change live here.
Change a value, save the file, restart the bot.
"""

# ---------------- MODE ----------------
# PAPER only. Live trading is deliberately NOT built yet.
MODE = "PAPER"

# ---------------- CAPITAL ----------------
PAPER_CAPITAL_USD = 6.18         # paper money = your real Delta balance (USD). Changing it resets paper cash when flat
USD_INR_RATE = 85.0              # only used to show rupee values on the dashboard

# ---------------- SESSION (IST) ----------------
SESSION_START_HOUR = 18          # 6 PM: session opens
SESSION_EXIT_HOUR = 17           # 5 PM next day: close everything, no trades till 6 PM
BUY_HOURS = [18, 20, 22, 0, 2, 4, 6, 8, 10, 12, 14, 16]
SELL_HOURS = [19, 21, 23, 1, 3, 5, 7, 9, 11, 13, 15]
ACTION_WINDOW_MINUTES = 10       # an hourly action may run up to 10 min after the hour (if the bot was late)
LOOP_SECONDS = 20                # how often the bot wakes up to check the clock

# ---------------- SLEEP WINDOW (you can't trade then) ----------------
# No buys/sells from 11 PM to 7 AM IST. Your stop-loss order on Delta protects you overnight.
SLEEP_START_HOUR = 23
SLEEP_END_HOUR = 7

# ---------------- PHONE ALERTS (via Journal / Pushover, Render only) ----------------
ALERTS_ENABLED = True
NEAR_SL_WARN_FRACTION = 0.80     # warn at 80% of the way to the stop-loss (40% when SL is 50%, 20% when SL is 25%)
PRE_SLEEP_REMINDER = (22, 50)    # 10:50 PM: "place SL order on Delta before sleeping"
PRE_EXIT_REMINDER = (16, 50)     # 4:50 PM: "close everything by 5 PM"

# ---------------- DIRECTION ----------------
# Green = BTC price now > today's daily open. Daily candle opens at 05:30 IST (00:00 UTC).
DIRECTION_SYMBOL = "BTCUSD"      # Delta perpetual used for price + daily open
DAY_OPEN_UTC_HOUR = 0            # 0 = 05:30 IST
# True  = direction decided at the session's first buy (6 PM) and kept all session. No flips.
# False = re-check direction every buy hour; if it flips, close the old side and buy the new one.
LOCK_DIRECTION_FOR_SESSION = True

# ---------------- SIZING ----------------
BUY_PCT_OF_CASH = 0.25           # 25% of cash left on every buy
SELL_PCT_OF_LOTS = 0.50          # 50% of lots held on every sell hour, rounded UP (5 -> 3, 1 -> 1)
LOT_SIZE_BTC = 0.001             # one Delta BTC option lot = 0.001 BTC

# ---------------- STRIKE SELECTION ----------------
MAX_PREMIUM_USD = 400.0          # option price (quoted per 1 BTC) must be below this
MAX_STRIKES_FROM_ATM = 50        # if ATM is too costly, keep moving OTM strike by strike; take the CLOSEST one under the cap
MAX_SPREAD_PCT = 0.10            # skip if (ask - bid) / mid > 10%
MIN_MINUTES_TO_EXPIRY = 30       # never buy an option with less than 30 min left

# ---------------- RISK ----------------
# Stop-loss = 50% of the money paid for the lots still open (Delta's "Realized CF").
# Example: paid Rs 169 for 5 lots -> close all if open loss reaches Rs 85.
POSITION_STOP_LOSS_PCT = 0.50
# After a 2nd buy (added on profit) the stop-loss tightens to 25% of the money paid for open lots.
# Back to 50% once everything is closed and a fresh position starts.
ADDED_POSITION_STOP_LOSS_PCT = 0.25
STOP_LOSS_CHECK_SECONDS = 20     # stop-loss checked every 20 s, any time (not only on the hour)
COOL_OFF_AFTER_SL = True         # after a stop-loss, skip the NEXT hour's action (buy or sell), then carry on
WAIT_WHEN_IN_LOSS = True         # at a BUY hour, if open lots are in loss: no new buy, wait
STALE_PRICE_SECONDS = 120        # do not trade if price data is older than 2 minutes

# ---------------- FEES (paper estimate, edit to match Delta's fee page) ----------------
FEE_RATE_OF_NOTIONAL = 0.0003    # 0.03% of (spot x quantity)
FEE_CAP_PCT_OF_PREMIUM = 0.10    # fee never more than 10% of premium paid/received
GST_RATE = 0.18                  # GST on fees

# ---------------- API ----------------
API_BASE_URL = "https://api.india.delta.exchange"
API_TIMEOUT_SECONDS = 15

# ---------------- DASHBOARD ----------------
DASHBOARD_PORT = 8003
