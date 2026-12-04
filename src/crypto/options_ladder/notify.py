"""Phone alerts for the ladder. Sent through the Journal (Pushover), same route as the scanner's alerts."""
import logging
import os

import requests

from . import settings

logger = logging.getLogger("OptionsLadderNotify")


def send(title, message, loud=True):
    if not settings.ALERTS_ENABLED:
        return False
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from .engine import in_sleep_window
    if in_sleep_window(datetime.now(ZoneInfo("Asia/Kolkata")).hour):
        loud = False                      # never wake you up; message waits silently on the phone
    ok = _post_to_journal(title, message, loud)
    if not ok and not os.getenv("RENDER"):
        logger.warning("Ladder alert not delivered (check ADMIN_TOKEN / JOURNAL_URL in config/.env)")
    logger.info(f"Ladder alert {'sent' if ok else 'not sent'}: {title} | {message}")
    return ok


def _post_to_journal(title, message, loud):
    """Same route as the scanner's phone messages (Journal /api/notify -> Pushover), but allowed from the
    laptop too: the ladder must run on the laptop when it watches your real account (Delta needs an Indian IP)."""
    if os.getenv("FINPLUS_ENV") == "test" or os.getenv("FINPLUS_ENVIRONMENT") == "test":
        return False
    key = os.getenv("ADMIN_TOKEN", "").strip()
    if not key:
        return False
    url = os.getenv("JOURNAL_URL", "https://finplus-trading-journal.onrender.com").rstrip("/") + "/api/notify"
    try:
        r = requests.post(url, json={"title": title[:250], "message": message[:1024], "priority": 0 if loud else -1},
                          headers={"Authorization": f"Bearer {key}"}, timeout=60)
        return r.status_code == 200 and bool(r.json().get("delivered"))
    except Exception as e:
        logger.warning(f"Ladder alert failed: {e}")
        return False
