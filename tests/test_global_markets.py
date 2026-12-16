from src.btst import global_markets as g


def test_gift_parses_or_is_none():
    assert g.parse_gift(None) is None
    assert g.parse_gift({"giftnifty": {"LASTPRICE": 25675, "PERCHANGE": -0.21}}) == {"price": 25675.0, "change_pct": -0.21}


def test_nse_down_keeps_the_last_value(monkeypatch):
    last = {"name": "GIFT Nifty", "price": 1.0, "change_pct": 0.0, "at": 1}
    monkeypatch.setattr(g, "_cache", {"tried": 0.0, "item": last})
    monkeypatch.setattr(g.NSEClient, "get", lambda self, path, timeout=10.0: None)
    assert g.snapshot() == {"items": [last]}
