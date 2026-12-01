import numpy as np
import pandas as pd

from src.feeds.index_futures import IndexFutures


class Store:
    def __init__(self, frames):
        self.frames = frames
    def get_candles_as_dataframe(self, key, tf, limit=600):
        return self.frames.get(key, pd.DataFrame())


class Feed:
    scrip_registry = {}


def _df(trend=1.0, n=120):
    idx = pd.date_range("2026-12-01 09:15", periods=n, freq="15min")
    c = 26000 + np.arange(n) * trend
    return pd.DataFrame({"Open": c, "High": c + 5, "Low": c - 5, "Close": c, "Volume": 1000.0}, index=idx)


def _fut(frames):
    f = IndexFutures(None, Feed(), Store(frames))
    f.keys = {k.split("_FUT")[0]: k for k in frames}
    f._date = __import__("datetime").date.today().isoformat()
    return f


def test_spot_equivalent_shifts_by_basis():
    f = _fut({"NIFTY_FUT_1": _df()})
    out = f.spot_equivalent_df("NIFTY", spot_ltp=26000.0, fut_ltp=26100.0)
    assert round(float(out["Close"].iloc[0]), 2) == 25900.0 and out["Volume"].iloc[0] == 1000.0


def test_wrong_code_gap_is_rejected():
    f = _fut({"NIFTY_FUT_1": _df()})
    assert f.spot_equivalent_df("NIFTY", spot_ltp=50000.0, fut_ltp=26100.0).empty


def test_confirmation_counts_agreement():
    f = _fut({"BANKNIFTY_FUT_1": _df(1.0), "FINNIFTY_FUT_2": _df(1.0), "MIDCPNIFTY_FUT_3": _df(-1.0)})
    c = f.confirmation(1)
    assert c["agree"] == 2 and c["against"] == 1
    assert f.confirmation(-1)["against"] == 2
