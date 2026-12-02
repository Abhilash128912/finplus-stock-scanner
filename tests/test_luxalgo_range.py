import numpy as np

from src.analytics import luxalgo_range as lx


def test_flat_range_makes_live_box_and_old_box_expires():
    n = 200
    c = np.concatenate([100 + np.cumsum(np.full(150, 0.5)), np.full(50, 175.0)])
    h, l = c + 0.2, c - 0.2
    r = lx.detect(h, l, c, atr_len=50)
    assert r["has_box"] and r["live"] and r["bottom"] < 175 < r["top"]
    # trend away for 10 bars after the range: box remains but is no longer live
    c2 = np.concatenate([c, 175 + np.cumsum(np.full(10, 3.0))])
    r2 = lx.detect(c2 + 0.2, c2 - 0.2, c2, atr_len=50)
    assert r2["has_box"] and not r2["live"]


def test_uses_shorter_atr_only_when_history_is_short():
    c = 100 + np.sin(np.arange(150) / 5)
    assert lx.detect(c + 1, c - 1, c, atr_len=500)["atr_len_used"] == 150 - 22
    c = 100 + np.sin(np.arange(700) / 5)
    assert lx.detect(c + 1, c - 1, c, atr_len=500)["atr_len_used"] == 500
