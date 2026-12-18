import datetime

from src.btst import service
from src.btst.engine import IST


class FakeEngine:
    def __init__(self, regimes):
        self.regimes, self.runs, self.state = list(regimes), 0, {}

    def refresh(self, wait=False):
        self.runs += 1
        self.state = {"status": "done", "context": {"regime": self.regimes.pop(0)}, "stocks": []}
        return self.state


def at(h, m):
    return datetime.datetime(2026, 12, 18, h, m, tzinfo=IST)


def test_choppy_holds_then_trend_validates(monkeypatch):
    eng = FakeEngine(["CHOPPY", "UPTREND"])
    sent = []
    monkeypatch.setattr(service, "ENGINE", eng)
    monkeypatch.setattr(service, "send_picks", lambda st: sent.append(st["context"]["regime"]) or [])
    trend = iter(["CHOPPY_DIVERGENT", "STRONG_UPTREND"])
    monkeypatch.setattr(service, "regime_now", lambda: next(trend))
    mem = {}
    service.step(at(10, 30), mem)                    # choppy -> held, nothing sent
    assert eng.runs == 1 and not sent and "held" in service.LAST_SENT["status"]
    service.step(at(10, 32), mem)                    # under 5 minutes: no re-check
    assert eng.runs == 1
    service.step(at(10, 36), mem)                    # still choppy-divergent: still held
    assert eng.runs == 1 and not sent
    service.step(at(10, 56), mem)                    # strong uptrend: re-run and send
    assert eng.runs == 2 and sent == ["UPTREND"]
    service.step(at(11, 30), mem)                    # once a day only
    assert eng.runs == 2


def test_downtrend_validates_at_once(monkeypatch):
    eng = FakeEngine(["DOWNTREND"])
    sent = []
    monkeypatch.setattr(service, "ENGINE", eng)
    monkeypatch.setattr(service, "send_picks", lambda st: sent.append(1) or [])
    service.step(at(10, 31), {})
    assert sent == [1]


def test_nothing_after_cutoff(monkeypatch):
    eng = FakeEngine(["CHOPPY"])
    monkeypatch.setattr(service, "ENGINE", eng)
    monkeypatch.setattr(service, "regime_now", lambda: "UPTREND")
    mem = {}
    service.step(at(10, 30), mem)
    service.step(at(15, 15), mem)
    assert eng.runs == 1
