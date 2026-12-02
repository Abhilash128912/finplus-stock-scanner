import math
from src.crypto.multi_timeframe_coiling import MultiTimeframeCoilingEngine


def test_chart_series_has_candles_emas_and_boxes():
    candles = []
    for i in range(600):
        px = 100 + (5 * math.sin(i / 7.0) if i < 300 else 0.05 * (i % 5)) + (i - 300) * 0.3 * (i > 520)
        candles.append({"time": 1796000000 + i * 900, "open": px, "high": px + 0.5, "low": px - 0.5, "close": px, "volume": 10})
    out = MultiTimeframeCoilingEngine().compute_chart_series(candles, ltp_override=candles[-1]["close"])
    assert len(out["candles"]) == 200 and out["ema20"] and out["ema50"]
    assert out["boxes"], "a flat stretch should give a range box"
    assert out["current_box"]["top"] > out["current_box"]["bottom"]
