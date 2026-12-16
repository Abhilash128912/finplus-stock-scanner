from src.btst import global_markets as g


def test_tradingview_rows_become_named_numbers():
    payload = {"data": [{"s": "TVC:UKOIL", "d": [85.421, 2.4835]}, {"s": "SP:SPX", "d": [None, None]}, {"s": "OTHER", "d": [1, 1]}]}
    assert g.parse_tv(payload) == {"brent": {"name": "Brent crude", "price": 85.42, "change_pct": 2.48}}


def test_gift_missing_is_none():
    assert g.parse_gift(None) is None
    assert g.parse_gift({"giftnifty": {"LASTPRICE": 25675, "PERCHANGE": -0.21}}) == {"price": 25675.0, "change_pct": -0.21}


def test_a_source_that_fails_keeps_its_last_value(monkeypatch):
    monkeypatch.setattr(g, "_cache", {"at": 0.0, "items": {"brent": {"name": "Brent crude", "price": 84.0, "change_pct": 1.0, "at": 1}}})
    monkeypatch.setattr(g, "_fetch", lambda: {"gift": {"name": "GIFT Nifty", "price": 1.0, "change_pct": 0.0}})
    assert [x["name"] for x in g.snapshot()["items"]] == ["GIFT Nifty", "Brent crude"]
