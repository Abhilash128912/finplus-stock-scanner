"""Starts the ladder inside the scanner (background thread) and exposes its page + API."""
import logging
import os
import threading

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from . import page, settings
from .engine import Engine

logger = logging.getLogger("OptionsLadderService")
router = APIRouter()
_engine = None
_lock = threading.Lock()


def load_shared_env():
    """Laptop: read the ladder's settings from D:\\AI_APPS\\config\\.env (never overrides what is already set)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), *[".."] * 4, "config", ".env")
    path = os.path.normpath(path)
    if not os.path.exists(path):
        return
    wanted = ("LADDER_DELTA_API_KEY", "LADDER_DELTA_API_SECRET", "BTC_LADDER_ENABLED", "ADMIN_TOKEN", "JOURNAL_URL")
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k in wanted and v and not os.getenv(k):
                os.environ[k] = v


def enabled():
    if os.getenv("FINPLUS_ENV") == "test" or os.getenv("FINPLUS_ENVIRONMENT") == "test":
        return False
    load_shared_env()
    flag = os.getenv("BTC_LADDER_ENABLED")
    if flag is not None:
        return flag == "1"
    return bool(os.getenv("RENDER"))      # default: runs only on Render, not on the laptop copy


def start():
    """Start once. Safe to call again (e.g. after Render wake-up): restarts the thread if it died."""
    global _engine
    if not enabled():
        logger.info("BTC options ladder disabled (BTC_LADDER_ENABLED=0 or test env)")
        return None
    with _lock:
        if _engine is None:
            from .real_account import RealBroker, account_from_env
            account = account_from_env()
            cloud = None
            try:
                from .cloud_store import FirestoreStore
                cloud = FirestoreStore("btc_options_ladder_real" if account else "btc_options_ladder")
            except Exception as e:
                logger.warning(f"Options ladder: no Firebase store ({e}); local files only")
            if account:
                logger.info("Options ladder: REAL mode - watching your Delta account (read-only)")
                _engine = Engine(broker=RealBroker(account, cloud=cloud))
            else:
                from .paper_broker import PaperBroker
                _engine = Engine(broker=PaperBroker(cloud=cloud))
        if not _engine.running:
            threading.Thread(target=_engine.run_forever, daemon=True, name="btc-options-ladder").start()
            logger.info("BTC options ladder started (PAPER)")
    return _engine


def get_engine():
    return _engine


@router.get("/ladder", response_class=HTMLResponse)
def ladder_page():
    if _engine is None:
        return HTMLResponse("<h1>BTC Options Ladder is not running</h1><p>It runs on Render only. To run it here, set BTC_LADDER_ENABLED=1 and restart.</p>")
    try:
        return HTMLResponse(page.render(_engine))
    except Exception as e:              # real mode: Delta refused the key / IP -> show why, don't crash
        import html as _html
        return HTMLResponse("<h1>BTC Options Ladder</h1><p style='color:#f85149'>Can't read your Delta account: "
                            f"{_html.escape(str(e))}</p><p>The bot keeps running and alerts you hourly until this is fixed.</p>")


@router.get("/api/ladder/status")
def ladder_status():
    if _engine is None:
        return {"running": False}
    b = _engine.broker
    try:
        b.cash
    except Exception as e:              # real mode: Delta refused the key / IP -> show why, don't crash
        return {"running": _engine.running, "mode": "REAL (read-only, suggestions)",
                "account_error": str(e), "last_error": _engine.last_error,
                "session": b.state.get("session"), "recent_trades": b.state.get("trades", [])[-20:]}
    return {"running": _engine.running,
            "mode": "REAL (read-only, suggestions)" if getattr(b, "is_real", False) else settings.MODE, "cash_usd": round(b.cash, 4),
            "open_pnl_usd": round(_engine.last_unrealised, 4), "open_lots": b.total_lots(),
            "positions": b.positions, "session": b.state.get("session"),
            "last_error": _engine.last_error, "recent_trades": b.state.get("trades", [])[-20:],
            "summaries": b.state.get("summaries", [])[-14:]}
