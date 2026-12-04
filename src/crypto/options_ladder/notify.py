"""Phone alerts for the ladder. Sent through the Journal (Pushover), same route as the scanner's alerts."""
import logging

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
    try:
        from src.notifications.ntfy_dispatcher import relay_via_journal
        ok = relay_via_journal(title, message, ntfy_priority=4 if loud else 3)
    except Exception as e:
        logger.warning(f"Ladder alert failed: {e}")
        ok = False
    logger.info(f"Ladder alert {'sent' if ok else 'not sent'}: {title} | {message}")
    return ok
