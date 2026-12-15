"""Fresh start 15-Dec-2026: direct phone messages (ntfy.sh, Pushover) from this app are dropped."""
import requests

import src.utils.alert_guard as guard  # noqa: F401  (importing it installs the guard)


def test_direct_phone_posts_are_dropped():
    for url in ("https://ntfy.sh/Finplus-Market", "https://api.pushover.net/1/messages.json"):
        r = requests.post(url, data="hello", timeout=1)
        assert r.status_code == 200 and "guard" in r.json()


def test_install_twice_is_harmless():
    assert guard.install() is False
