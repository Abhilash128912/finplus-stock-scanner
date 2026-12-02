import time

from src.storage import candle_archive as ca


def test_push_drops_forming_bar(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "k")
    monkeypatch.setenv("RENDER", "1")
    sent = []
    monkeypatch.setattr(ca, "_post", lambda path, items: sent.append((path, items)))
    monkeypatch.setattr(ca.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda s: target(*args)})())
    now = int(time.time() * 1000) // 900_000 * 900_000        # current 15m bar start
    ca.push_candles({"TCS": [{"ts": now - 3600_000, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},   # closed
                             {"ts": now, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},              # forming
                             {"ts": now - 3600_000 + 21 * 60_000, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]})  # misaligned
    assert len(sent[0][1][0]["candles"]) == 1


def test_misaligned_broker_bar_is_not_stored(tmp_path):
    from src.storage.candle_store import CandleStore
    cs = CandleStore(db_path=str(tmp_path / "c.db"))
    base = 1796180400  # a 15m boundary (UTC seconds)
    n = cs.save_broker_candles("TCS", "15m", [{"ts": base, "o": 1, "h": 2, "l": 1, "c": 2, "v": 5},
                                              {"ts": base + 21 * 60, "o": 1, "h": 2, "l": 1, "c": 2, "v": 5}])
    assert n == 1


def test_laptop_does_not_push(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "k")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("CANDLE_ARCHIVE_PUSH", raising=False)
    assert not ca.push_enabled()


def test_restore_saves_into_store(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "k")
    saved = {}

    class Store:
        def save_broker_candles(self, sym, tf, candles):
            saved[sym] = len(candles)
            return len(candles)

    class R:
        status_code = 200
        def json(self):
            return {"candles": {"TCS": [{"ts": 1, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}] * 3}}

    monkeypatch.setattr(ca.requests, "get", lambda *a, **k: R())
    assert ca.restore(["TCS", "INFY"], Store()) == {"TCS": 3}


def test_scan_logger_one_row_per_state_per_bar(monkeypatch):
    log = ca.ScanLogger()
    res = {"symbol": "TCS", "ignition_state": "REJECTED_ORDER_FLOW", "signal_direction": 0, "reason": "x"}
    log.add(res, "INTRADAY_CASH", "2026-12-02 10:15")
    log.add(res, "INTRADAY_CASH", "2026-12-02 10:15")
    log.add({"symbol": "TCS", "ignition_state": "NEUTRAL"}, "INTRADAY_CASH", "2026-12-02 10:15")
    log.add(res, "INTRADAY_CASH", "2026-12-02 10:30")
    assert len(log._batch) == 2
