"""
Phone-message guard (fresh start, 15-Dec-2026).

Until the new year only the Trading Journal may message the phone, and it only passes Swing and BTST messages
(its own trade alerts cover Commodities, BTST and Swing). So every other app drops any direct POST to a phone
service (ntfy.sh, Pushover) here. Messages relayed to the Journal (/api/notify) are not affected.

Switch it off for one app by setting PHONE_ALERTS_FROM_APP=1 in that app's environment.
"""
from __future__ import annotations

import logging
import os

import requests

logger = logging.getLogger("AlertGuard")
BLOCKED_HOSTS = ("ntfy.sh", "api.pushover.net")
_installed = False


def install() -> bool:
    """Wraps requests so direct phone messages are dropped. Safe to call more than once."""
    global _installed
    if _installed or os.getenv("PHONE_ALERTS_FROM_APP") == "1":
        return False
    original = requests.sessions.Session.request

    def guarded(self, method, url, *args, **kwargs):
        if str(method).upper() == "POST" and any(h in str(url) for h in BLOCKED_HOSTS):
            logger.info("Phone message dropped by the alert guard: %s", str(url)[:80])
            resp = requests.Response()
            resp.status_code = 200
            resp._content = b'{"guard":"phone messages from this app are off"}'
            resp.url = str(url)
            return resp
        return original(self, method, url, *args, **kwargs)

    requests.sessions.Session.request = guarded
    _installed = True
    return True


install()
