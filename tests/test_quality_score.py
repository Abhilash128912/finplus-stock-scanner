from src.analytics import quality_score as qs
from src.paper.live_paper_tracker import build_scanner_pick


def _stock(sym, px, o, d=0, vol=1.0):
    return {"symbol": sym, "category": "INTRADAY_CASH", "last_price": px, "day_open": o,
            "signal_direction": d, "vol_pace": vol}


def test_market_stats_and_best_short():
    universe = [_stock(f"S{i}", 99.0, 100.0) for i in range(70)] + [_stock(f"U{i}", 101.0, 100.0) for i in range(30)]
    st = qs.market_stats(universe)
    assert round(st["share_up"], 2) == 0.30 and round(st["median_move"], 2) == -1.0
    weak = _stock("WEAK", 97.0, 100.0, d=-1)                    # 2% weaker than the typical stock, 70% of market down
    q = qs.score(weak, st, "10:30")
    assert q["score"] >= 90 and q["parts"]["strength"] == 20 and q["parts"]["market"] == 20


def test_late_or_against_market_scores_low():
    st = {"median_move": -1.0, "share_up": 0.3, "stocks": 100}
    late = qs.score(_stock("A", 97.0, 100.0, d=-1), st, "14:00")
    assert late["score"] < 90
    against = qs.score(_stock("B", 103.0, 100.0, d=1), st, "10:30")   # long while 70% of stocks fall
    assert against["score"] < 70
    spike = qs.score(_stock("C", 97.0, 100.0, d=-1, vol=3.0), st, "10:30")
    assert spike["parts"]["volume_spike"] == -10
    assert qs.score(_stock("D", 100.0, 100.0, d=0), st, "10:30") is None


def test_cash_pick_targets_one_r():
    kw = dict(is_option=False, price_source="REAL_QUOTE", opt_entry_prem=0, opt_sl=0, opt_scrip_code=None,
              opt_type=None, real_quote=None, eq_scrip_code="NSE_1")
    p = build_scanner_pick(sector="INTRADAY_CASH", symbol="CGCL", action="SELL", entry_price=220.0, stop_loss=222.0, **kw)
    assert p["target"] == 218.0
    p = build_scanner_pick(sector="INTRADAY_CASH", symbol="LT", action="BUY", entry_price=100.0, stop_loss=99.0, **kw)
    assert p["target"] == 101.0
