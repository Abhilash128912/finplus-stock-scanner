"""The header status pill must not call early-morning hours 'post-market'."""
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")


def test_early_morning_is_not_labelled_post_market():
    pre_open = HTML.index("} else if (istHours < 9) {")
    post = HTML.index("'NSE/BSE: CLOSED (POST-MARKET)'")
    # the before-09:00 branch comes first, so it catches the morning hours
    assert pre_open < post
    assert "OPENS 09:15 IST" in HTML[pre_open:post]
