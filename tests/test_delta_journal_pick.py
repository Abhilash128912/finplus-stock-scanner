from src.crypto.crypto_scheduler import build_journal_pick

BASE = {"symbol": "ETHUSD", "display_name": "ETH Perp", "entry_price": 3000.0, "stop_loss": 2950.0,
        "target_1": 3100.0, "confluence_score": 90, "grade": "A", "reason": "breakout"}


def test_confirmed_long_and_short_are_sent():
    assert build_journal_pick(dict(BASE, action="BUY_LONG"))["direction"] == "LONG"
    short = build_journal_pick(dict(BASE, action="SELL_SHORT", stop_loss=3050.0))
    assert short["direction"] == "SHORT" and short["market"] == "CRYPTO" and short["source"] == "delta"


def test_watch_or_low_score_not_sent():
    assert build_journal_pick(dict(BASE, action=None)) is None
    assert build_journal_pick(dict(BASE, action="BUY_LONG", confluence_score=60)) is None
    assert build_journal_pick(dict(BASE, action="BUY_LONG", stop_loss=None)) is None


def test_hold_confirm_needs_second_scan():
    from src.crypto.crypto_scheduler import HoldConfirm
    h = HoldConfirm()
    assert h.confirm("ETHUSD", "LONG", now=0) is False
    assert h.confirm("ETHUSD", "LONG", now=45) is True
    h.reset("ETHUSD")
    assert h.confirm("ETHUSD", "LONG", now=90) is False
