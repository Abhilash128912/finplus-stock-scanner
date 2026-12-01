from src.paper.live_paper_tracker import build_scanner_pick

KW = dict(price_source="REAL_QUOTE", opt_entry_prem=0.0, opt_sl=0.0, opt_scrip_code="", opt_type="CE",
          real_quote=None, confluence_score=88, grade="A", notes="range break")


def test_cash_buy_and_sell():
    p = build_scanner_pick(sector="INTRADAY_CASH", symbol="COFORGE", action="BUY", entry_price=1500.0,
                           stop_loss=1480.0, is_option=False, eq_scrip_code="NSE_11543", **KW)
    assert p["market"] == "NSE_EQ" and p["direction"] == "LONG" and p["scrip_code"] == "NSE_11543"
    s = build_scanner_pick(sector="INTRADAY_CASH", symbol="COFORGE", action="SELL", entry_price=1500.0,
                           stop_loss=1520.0, is_option=False, eq_scrip_code="NSE_11543", **KW)
    assert s["direction"] == "SHORT"


def test_cash_without_scrip_not_sent():
    assert build_scanner_pick(sector="INTRADAY_CASH", symbol="X", action="BUY", entry_price=10.0,
                              stop_loss=9.0, is_option=False, eq_scrip_code=None, **KW) is None


def test_option_real_quote_sent_as_long_premium():
    kw = dict(KW, opt_entry_prem=120.0, opt_sl=84.0, opt_scrip_code="NFO_12345", opt_type="PE",
              real_quote={"trading_symbol": "NIFTY25DEC24000PE"})
    p = build_scanner_pick(sector="INDEX_OPTIONS", symbol="NIFTY", action="SELL", entry_price=24000.0,
                           stop_loss=24100.0, is_option=True, eq_scrip_code=None, **kw)
    assert p["market"] == "NSE_IDX_OPT" and p["direction"] == "LONG" and p["entry"] == 120.0
    assert p["instrument"] == "NIFTY25DEC24000PE" and p["symbol"] == "NIFTY PE"


def test_synthetic_option_not_sent():
    kw = dict(KW, price_source="SYNTHETIC", opt_entry_prem=110.0, opt_sl=77.0, opt_scrip_code="")
    assert build_scanner_pick(sector="INDEX_OPTIONS", symbol="NIFTY", action="BUY", entry_price=24000.0,
                              stop_loss=23900.0, is_option=True, eq_scrip_code=None, **kw) is None


def test_scanner_does_not_forward_mcx_or_crypto():
    for sector in ("COMMODITIES", "CRYPTO"):
        assert build_scanner_pick(sector=sector, symbol="CRUDEOILM", action="BUY", entry_price=6000.0,
                                  stop_loss=5950.0, is_option=False, eq_scrip_code="MCX_1", **KW) is None


def test_option_pick_carries_underlying_chart_stop():
    kw = dict(KW, opt_entry_prem=40.0, opt_sl=28.0, opt_scrip_code="NFO_1", opt_type="CE",
              real_quote={"trading_symbol": "COFORGE25DEC1500CE"})
    p = build_scanner_pick(sector="STOCK_OPTIONS", symbol="COFORGE", action="BUY", entry_price=1500.0,
                           stop_loss=1488.0, is_option=True, eq_scrip_code="NSE_11543", **kw)
    assert p["underlying_scrip"] == "NSE_11543" and p["underlying_stop"] == 1488.0 and p["underlying_dir"] == "LONG"
