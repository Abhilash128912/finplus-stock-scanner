"""Only BTST stock options and swing picks are sent to the Journal from this app."""
import pytest

from src.notifications import journal_sender as J


@pytest.fixture()
def posted(monkeypatch):
    out = []

    class Now:
        def __init__(self, target, args, daemon):
            self.args = args

        def start(self):
            out.append(self.args[0]["market"])
    monkeypatch.setenv("RENDER", "1")
    monkeypatch.delenv("JOURNAL_MARKETS", raising=False)
    monkeypatch.setattr(J.threading, "Thread", Now)
    monkeypatch.setattr(J, "_sent", set())
    return out


@pytest.mark.parametrize("market", ["NSE_EQ", "NSE_OPT", "NSE_IDX_OPT", "CRYPTO"])
def test_other_markets_are_not_sent(posted, market):
    assert J.send_pick({"source": "scanner", "market": market, "symbol": "X", "direction": "LONG"}, "t") is False
    assert posted == []


@pytest.mark.parametrize("market", ["NSE_BTST", "NSE_SWING"])
def test_kept_markets_are_sent(posted, market):
    assert J.send_pick({"source": "scanner", "market": market, "symbol": "X", "direction": "LONG"}, "t") is True
    assert posted == [market]
