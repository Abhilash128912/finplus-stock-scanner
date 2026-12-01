"""
FinPlus+ - send confirmed trade picks to the Journal signal inbox (the only paper trader).

POST {JOURNAL_URL}/api/signals with Bearer ADMIN_TOKEN. Runs in a background thread so a slow
or sleeping journal never delays scanning. The same pick (source+symbol+direction+bar) is sent once.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Dict, Set

import requests

from src.utils.time_and_logger import setup_logger

logger = setup_logger("JournalSender")
DEFAULT_JOURNAL_URL = "https://finplus-trading-journal.onrender.com"
_sent: Set[str] = set()
_lock = threading.Lock()


def _post(payload: Dict[str, Any]) -> None:
    key = os.getenv("ADMIN_TOKEN", "").strip()
    if not key:
        logger.warning("ADMIN_TOKEN not set: pick not sent to journal (%s %s)", payload.get("symbol"), payload.get("direction"))
        return
    url = os.getenv("JOURNAL_URL", DEFAULT_JOURNAL_URL).rstrip("/") + "/api/signals"
    try:
        resp = requests.post(url, json=payload, headers={"Authorization": f"Bearer {key}"}, timeout=90)
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        logger.info("Pick %s %s -> journal: HTTP %s %s %s", payload["symbol"], payload["direction"],
                    resp.status_code, body.get("status"), body.get("reason") or "")
    except requests.RequestException as exc:
        logger.warning("Journal unreachable for pick %s %s: %s", payload["symbol"], payload["direction"], type(exc).__name__)


def send_pick(payload: Dict[str, Any], bar_key: str) -> bool:
    """Queues one pick for the journal. Returns False if this exact pick was already sent."""
    key = f"{payload['source']}|{payload['symbol']}|{payload['direction']}|{bar_key}"
    with _lock:
        if key in _sent:
            return False
        _sent.add(key)
        if len(_sent) > 5000:
            _sent.clear()
            _sent.add(key)
    threading.Thread(target=_post, args=(payload,), daemon=True).start()
    return True
