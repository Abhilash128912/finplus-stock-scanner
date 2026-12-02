from src.analytics import watch_list as wl


def _u(n):
    return [{"symbol": f"S{i}", "category": "INTRADAY_CASH"} for i in range(n)] + [{"symbol": "NIFTY", "category": "INDEX_OPTIONS"}]


def test_ranks_both_sides_and_keeps_indices_and_open_trades():
    quotes = {f"S{i}": {"ltp": 100 + (i - 100) * 0.02, "day_open": 100, "prev_close": 100, "volume": 1000} for i in range(200)}
    out = wl.build(_u(200), quotes, "10:30", keep=["S100"], size=20)
    s = out["symbols"]
    assert "NIFTY" in s and "S100" in s                    # index and a stock in a trade always analysed
    assert "S199" in s and "S0" in s                       # strongest and weakest
    assert len(s) < 200 and "S95" not in s                 # middle of the pack skipped


def test_movers_always_in():
    quotes = {f"S{i}": {"ltp": 100.0, "day_open": 100, "volume": 1} for i in range(200)}
    quotes["S7"]["ltp"] = 103.0
    out = wl.build(_u(200), quotes, "11:00", size=2)
    assert "S7" in out["symbols"]


def test_fail_open_without_prices():
    out = wl.build(_u(200), {}, "10:00")
    assert out["symbols"] is None
