"""Index lot sizes come from the broker's contract list. Sensex goes from 20 to 25 with the January 2027 contracts."""
import datetime

import pytest

from src.analytics.shortlist_engine import ShortlistEngine
from src.feeds.option_quote_provider import IndstocksQuoteProvider as P


def c(ticker, expiry, lot):
    return {"ticker": ticker, "expiry": expiry, "lot_units": lot}


@pytest.fixture()
def contracts(monkeypatch):
    rows = {"SENSEX": [c("SENSEX", "2027-01-07", 25), c("SENSEX", "2026-12-17", 20), c("SENSEX", "2026-12-31", 20),
                       c("SENSEX50", "2026-12-10", 75)]}

    def load(self):
        self._instruments_by_symbol = rows
    monkeypatch.setattr(P, "_ensure_instruments_loaded", load)
    return rows


@pytest.mark.parametrize("today,lot", [("2026-12-16", 20), ("2026-12-31", 20), ("2027-01-01", 25)])
def test_lot_of_the_nearest_contract(contracts, today, lot):
    assert P().index_lot("SENSEX", 999, today=datetime.date.fromisoformat(today)) == lot


def test_unknown_symbol_uses_the_fallback(contracts):
    assert P().index_lot("NOPE", 7) == 7


def test_feed_failure_uses_the_fallback(monkeypatch):
    def boom(self):
        raise RuntimeError("broker down")
    monkeypatch.setattr(P, "_ensure_instruments_loaded", boom)
    assert P().index_lot("SENSEX", 20) == 20


@pytest.mark.parametrize("item", [None, {"symbol": "SENSEX", "lot_size": 20, "signal_direction": 0}])
def test_sensex_card_shows_the_broker_lot(monkeypatch, item):
    from src.paper.indmoney_live_feed import INDMoneyLiveFeed
    monkeypatch.setattr(INDMoneyLiveFeed, "fetch_batch_quotes", lambda self, s: {"SENSEX": {"ltp": 83700.0}})
    monkeypatch.setattr(P, "index_lot", lambda self, sym, default, today=None: 25)
    card = ShortlistEngine()._format_index_radar(item, default_sym="SENSEX", default_lot=20, default_step=100)
    assert card["lot_size"] == 25
