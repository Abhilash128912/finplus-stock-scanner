from src.btst import book_queue

Q = {"live_price": 360.0, "market_depth": {"5001": {"depth": [
    {"buy": {"price": 359.9, "quantity": 100}, "sell": {"price": 360.1, "quantity": 40}},
    {"buy": {"price": 359.8, "quantity": 35}, "sell": {"price": 360.2, "quantity": 60}}]}}}


def test_from_quote_totals_and_best_prices():
    b = book_queue.from_quote(Q, "5001")
    assert b == {"bid_qty": 135.0, "ask_qty": 100.0, "best_bid": 359.9, "best_ask": 360.1}


def test_note_and_reason_record_only():
    pick = {"symbol": "NATGASMINI", "entry": 360.0, "stop_loss": 356.0, "reason": "breakout TEST"}
    out = book_queue.add_to_reason(pick, book_queue.from_quote(Q, "5001"))
    assert out["reason"] == "breakout TEST | queue: buyers 135 vs sellers 100 (1.35x), gap 0.06%"
    assert {k: v for k, v in out.items() if k != "reason"} == {k: v for k, v in pick.items() if k != "reason"}


def test_missing_depth_never_breaks_a_call():
    assert book_queue.from_quote(None)["bid_qty"] is None
    assert book_queue.from_quote({"market_depth": "x"})["bid_qty"] is None
    assert book_queue.add_to_reason({"reason": None}, None)["reason"] == "queue: not given"
    assert book_queue.add_to_reason({"reason": "x" * 600}, None)["reason"].endswith("| queue: not given")


def test_send_picks_adds_queue_without_changing_prices(monkeypatch):
    from src.btst import service
    sent = []
    monkeypatch.setattr(book_queue, "fetch", lambda scrip, hdr: {"bid_qty": 1500.0, "ask_qty": 3000.0, "best_bid": 10.0, "best_ask": 10.4})
    import src.notifications.journal_sender as js
    monkeypatch.setattr(js, "send_pick", lambda p, bar_key: sent.append(p) or True)
    r = {"symbol": "TCS", "confidence": 80, "lot": 175, "notes": ["long build-up"],
         "strike": {"pick": {"scrip_code": "123", "premium": 10.2, "type": "CE", "custom": "TCS 3500 CE"}}}
    assert service.send_picks({"stocks": [r]}) == ["TCS 3500 CE"]
    p = sent[0]
    assert (p["entry"], p["stop_loss"], p["target"]) == (10.2, 5.1, 20.4)
    assert p["reason"].endswith("| queue: buyers 1,500 vs sellers 3,000 (0.50x), gap 3.92%")
