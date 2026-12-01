"""v2.8 candle data: live bars get real volume and no copied day-high wicks; broker candles saved correctly."""
import datetime

from src.storage.candle_store import CandleStore
from src.feeds.broker_history import BrokerHistory


def _ist(h, m):
    return datetime.datetime(2026, 12, 2, h, m, tzinfo=datetime.timezone.utc)  # IST wall clock convention


def test_new_bar_does_not_copy_day_high(tmp_path):
    cs = CandleStore(db_path=str(tmp_path / "c.db"))
    cs.update_live_candle_bar("ABC", "15m", 100.0, ist_now=_ist(9, 20), day_high=110.0, day_low=95.0, day_volume=1000)
    bar = cs.update_live_candle_bar("ABC", "15m", 101.0, ist_now=_ist(9, 31), day_high=110.0, day_low=95.0, day_volume=1600)
    assert bar["high"] == 101.0 and bar["low"] == 101.0   # old code made this bar 95-110


def test_new_day_high_inside_bar_is_captured(tmp_path):
    cs = CandleStore(db_path=str(tmp_path / "c.db"))
    cs.update_live_candle_bar("ABC", "15m", 100.0, ist_now=_ist(9, 31), day_high=110.0, day_low=95.0, day_volume=1000)
    bar = cs.update_live_candle_bar("ABC", "15m", 111.0, ist_now=_ist(9, 33), day_high=112.0, day_low=95.0, day_volume=1300)
    assert bar["high"] == 112.0


def test_bar_volume_is_day_volume_increase(tmp_path):
    cs = CandleStore(db_path=str(tmp_path / "c.db"))
    cs.update_live_candle_bar("ABC", "15m", 100.0, ist_now=_ist(9, 31), day_volume=1000)
    cs.update_live_candle_bar("ABC", "15m", 100.5, ist_now=_ist(9, 33), day_volume=1400)
    bar = cs.update_live_candle_bar("ABC", "15m", 100.7, ist_now=_ist(9, 36), day_volume=2000)
    assert bar["volume"] == 1000   # 400 + 600 (old code: always 0)


def test_broker_candles_align_with_live_bar_times(tmp_path):
    cs = CandleStore(db_path=str(tmp_path / "c.db"))
    ts = int(datetime.datetime(2026, 12, 2, 4, 0, tzinfo=datetime.timezone.utc).timestamp())  # 09:30 IST
    cs.save_broker_candles("ABC", "15m", [{"ts": ts, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 900}])
    live = cs.update_live_candle_bar("ABC", "15m", 1.6, ist_now=_ist(9, 40), day_volume=None)
    df = cs.get_candles_as_dataframe("ABC")
    assert len(df) == 1 and str(df.index[0]) == "2026-12-02 09:30:00"   # same bar, not a duplicate
    assert live["open"] == 1.0 and live["high"] == 2.0


def test_broker_history_batches_of_five(tmp_path, monkeypatch):
    import src.feeds.broker_history as bh
    calls = []

    class Resp:
        status_code = 200
        def __init__(self, codes):
            self.codes = codes
        def json(self):
            return {"data": {c: {"candles": [{"ts": 1796100000, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]} for c in self.codes}}

    def fake_get(url, headers, params, timeout):
        codes = params["scrip-codes"].split(",")
        calls.append(codes)
        return Resp(codes)

    class Auth:
        def get_auth_headers(self):
            return {"Authorization": "t"}

    monkeypatch.setattr(bh.requests, "get", fake_get)
    monkeypatch.setattr(bh, "PACE_SECONDS", 0)
    cs = CandleStore(db_path=str(tmp_path / "c.db"))
    h = BrokerHistory(Auth(), lambda s: f"NSE_{s}", cs)
    saved = h.backfill_full([f"S{i}" for i in range(12)])
    assert [len(c) for c in calls] == [5, 5, 2] and len(saved) == 12
