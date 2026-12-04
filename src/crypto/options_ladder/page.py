"""HTML page for the ladder (shown at /ladder on the scanner)."""
import html

from . import settings


def _cells(row, keys):
    return "".join(f"<td>{html.escape(str(row.get(k, '')))}</td>" for k in keys)


def render(engine):
    b = engine.broker
    s = b.state.get("session") or {}
    cash, rate = b.cash, settings.USD_INR_RATE
    pnl, opn = s.get("realised_pnl", 0.0), engine.last_unrealised
    cost = b.cost_of_open_lots()
    pos_rows = "".join(
        f"<tr><td>{p['symbol']}</td><td>{'CALL' if p['type'] == 'C' else 'PUT'}</td>"
        f"<td>{p['lots']}</td><td>{p['avg_price']:.2f}</td><td>{p['opened'][:16]}</td></tr>"
        for p in b.positions) or "<tr><td colspan=5>No open positions</td></tr>"
    tkeys = ["time_ist", "action", "type", "symbol", "lots", "price", "fees", "cash_left", "realised_pnl", "note"]
    trade_rows = "".join(f"<tr>{_cells(t, tkeys)}</tr>" for t in b.state.get("trades", [])[-30:][::-1]) \
        or "<tr><td colspan=10>No trades yet</td></tr>"
    dkeys = ["session_date", "direction", "start_cash", "end_cash", "pnl", "trades", "fees", "skipped", "sl_hits"]
    day_rows = "".join(f"<tr>{_cells(d, dkeys)}</tr>" for d in b.state.get("summaries", [])[-14:][::-1]) \
        or "<tr><td colspan=9>No finished sessions yet</td></tr>"
    from .engine import now_ist
    cool = s.get("cool_off_key")
    if cool and cool < now_ist().strftime("%Y-%m-%d %H"):
        cool = None
    status = (f"Running (cool-off: {cool[-2:]}:00 skipped)" if cool else "Running") if s else "Idle (5-6 PM)"
    if not engine.running:
        status = "Not running"
    direction = {"C": "CALLS", "P": "PUTS"}.get(s.get("direction"), "not set yet")
    err = f"<p class=err>Last error: {html.escape(engine.last_error)}</p>" if engine.last_error else ""
    return f"""<!doctype html><html><head><meta charset=utf-8>
<meta http-equiv=refresh content=30><meta name=viewport content="width=device-width,initial-scale=1">
<title>BTC Options Ladder</title><style>
body{{font-family:system-ui,Segoe UI,Arial;margin:16px;background:#0f1115;color:#e6e6e6}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:24px}}
.cards{{display:flex;gap:12px;flex-wrap:wrap}} .card{{background:#1a1d24;padding:12px 16px;border-radius:8px;min-width:150px}}
.card b{{display:block;font-size:20px}} table{{border-collapse:collapse;width:100%;font-size:13px}}
.wrap{{overflow-x:auto}} td,th{{border-bottom:1px solid #2a2e37;padding:6px;text-align:left;white-space:nowrap}}
.pos{{color:#3fb950}} .neg{{color:#f85149}} .err{{color:#f85149}}
.tag{{background:#d29922;color:#000;padding:2px 8px;border-radius:4px;font-size:12px}}
</style></head><body>
<h1>BTC Options Ladder <span class=tag>{'REAL ACCOUNT (suggestions only)' if getattr(b, 'is_real', False) else settings.MODE}</span></h1>{err}
<div class=cards>
<div class=card>Cash<b>${cash:.2f}</b>&asymp; Rs {cash * rate:,.0f}</div>
<div class=card>Session direction<b>{direction}</b>since {s.get('date', '-')} 6 PM</div>
<div class=card>Booked P&amp;L<b class={'pos' if pnl >= 0 else 'neg'}>${pnl:.4f}</b>this session</div>
<div class=card>Open P&amp;L<b class={'pos' if opn >= 0 else 'neg'}>${opn:.4f}</b>checked every 20 s</div>
<div class=card>Stop-loss level<b>-${cost * b.sl_pct():.4f}</b>{b.sl_pct():.0%} of ${cost:.4f} paid ({b.state.get('buys_in_position', 0)} buys)</div>
<div class=card>Open lots<b>{b.total_lots()}</b></div>
<div class=card>Status<b>{status}</b>SL hits this session: {s.get('sl_hits', 0)}</div>
</div>
<h2>Open positions</h2><div class=wrap><table><tr><th>Symbol</th><th>Type</th><th>Lots</th><th>Avg price</th><th>Opened</th></tr>{pos_rows}</table></div>
<h2>Last 30 trades</h2><div class=wrap><table><tr><th>Time</th><th>Action</th><th>Type</th><th>Symbol</th><th>Lots</th><th>Price</th><th>Fees</th><th>Cash left</th><th>P&amp;L</th><th>Note</th></tr>{trade_rows}</table></div>
<h2>Daily summaries</h2><div class=wrap><table><tr><th>Session</th><th>Dir</th><th>Start</th><th>End</th><th>P&amp;L</th><th>Trades</th><th>Fees</th><th>Skipped</th><th>SL hits</th></tr>{day_rows}</table></div>
<p style="color:#888;font-size:12px">Prices in USD. Page refreshes every 30 s. Data: /api/ladder/status</p>
</body></html>"""
