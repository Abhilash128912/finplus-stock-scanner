"""Company results dates for the BTST stocks, read once a day from Arthneeti's results calendar (it lists the board
meeting notices companies file with NSE). NSE's own calendar refuses this app's server.

Never a guess. Each stock is one of:
  announced      with its date
  not announced  the site knows the company and has no notice for this quarter yet
  unknown        the page did not open, looks old or different, or the site does not follow the company
The calendar page may list only the first 100 companies. When it is cut short, a stock that is not on it is looked up
on its own page of the same site."""
from __future__ import annotations

import datetime
import html
import json
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger("btst.results")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
SITE = "https://www.arthneeti.com"
SOURCE = "Arthneeti"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; personal results-date reader)"}
RETRY_SECONDS = 600          # a failed reading is tried again after 10 minutes at the earliest
MAX_AGE_DAYS = 3             # a page whose own "As of" date is older than this is not trusted
# The site's page name of each stock, each one opened and checked on 25-Dec-2026
SLUGS = {
    "RELIANCE": "reliance-industries-ltd", "TCS": "tata-consultancy-services-ltd", "BAJAJ-AUTO": "bajaj-auto-ltd",
    "INFY": "infosys-ltd", "HCLTECH": "hcl-technologies-ltd", "COFORGE": "coforge-ltd", "PERSISTENT": "persistent-systems-ltd",
    "LT": "larsen-toubro-ltd", "M&M": "mahindra-mahindra-ltd", "TVSMOTOR": "tvs-motor-company-ltd", "EICHERMOT": "eicher-motors-ltd",
    "HEROMOTOCO": "hero-motocorp-ltd", "MARUTI": "maruti-suzuki-india-ltd", "BHARTIARTL": "bharti-airtel-ltd",
    "TITAN": "titan-company-ltd", "DIXON": "dixon-technologies-india-ltd", "TRENT": "trent-ltd", "HAL": "hindustan-aeronautics-ltd",
    "SIEMENS": "siemens-ltd", "ABB": "abb-india-ltd", "POLYCAB": "polycab-india-ltd", "INDIGO": "interglobe-aviation-ltd",
    "SUNPHARMA": "sun-pharmaceutical-industries-ltd", "CIPLA": "cipla-ltd", "DIVISLAB": "divis-laboratories-ltd",
    "ASIANPAINT": "asian-paints-ltd", "HINDUNILVR": "hindustan-unilever-ltd", "BAJAJFINSV": "bajaj-finserv-ltd",
    "MUTHOOTFIN": "muthoot-finance-ltd", "BSE": "bse-ltd", "ADANIENT": "adani-enterprises-ltd",
    "ADANIPORTS": "adani-ports-special-economic-zone-ltd",
}
# The site has a page for MCX but no notices since at least the September 2026 quarter, so "no notice" means nothing
# there: MCX gets a date only if the calendar shows one, and is "unknown" otherwise.
NOT_FOLLOWED = {"MCX": "multi-commodity-exchange-of-india-ltd"}

_lock = threading.Lock()
_cache: Dict[str, Any] = {"day": None, "tried": 0.0, "data": None}


def quarter(today: datetime.date) -> str:
    """The quarter whose results come next, as the site writes it: 'Q3 FY27'. Filing deadlines: 14 Feb, 30 May, 14 Aug, 14 Nov."""
    y, md = today.year % 100, (today.month, today.day)
    for last, name in (((2, 14), f"Q3 FY{y:02d}"), ((5, 30), f"Q4 FY{y:02d}"), ((8, 14), f"Q1 FY{(y + 1) % 100:02d}"),
                       ((11, 14), f"Q2 FY{(y + 1) % 100:02d}")):
        if md <= last:
            return name
    return f"Q3 FY{(y + 1) % 100:02d}"


def _date(text: str) -> Optional[datetime.date]:
    try:
        return datetime.datetime.strptime(text.strip(), "%d %b %Y").date()
    except ValueError:
        return None


def _text(page: str) -> str:
    page = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


def _as_of(page: str) -> Optional[datetime.date]:
    m = re.search(r"As of\s+(\d{1,2} [A-Z][a-z]{2} \d{4})", _text(page))
    return _date(m.group(1)) if m else None


def parse_calendar(page: str, q: str) -> Optional[Dict[str, Any]]:
    """{"dates": {page name: date}, "complete": bool}, or None when this is not the calendar of quarter q."""
    for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page, flags=re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for part in (data.get("@graph") or [data]) if isinstance(data, dict) else data:
            if not isinstance(part, dict) or part.get("@type") != "ItemList" or q not in str(part.get("name")):
                continue
            items, dates = part.get("itemListElement") or [], {}
            for it in items:
                slug = re.search(r"/stocks/([a-z0-9-]+)", str(it.get("url") or ""))
                when = re.search(re.escape(q) + r" results (\d{1,2} [A-Z][a-z]{2} \d{4})$", str(it.get("name") or "").strip())
                d = _date(when.group(1)) if when else None
                if slug and d:
                    dates[slug.group(1)] = d
            return {"dates": dates, "complete": len(dates) == len(items) == part.get("numberOfItems")}
    return None


def parse_company(page: str, q: str) -> Dict[str, Any]:
    text = _text(page)
    m = re.search(r"will announce its " + re.escape(q) + r" results on (\d{1,2} [A-Z][a-z]{2} \d{4})", text)
    if m and _date(m.group(1)):
        return {"status": "announced", "date": _date(m.group(1)).isoformat()}
    if f"has not announced its {q} results date yet" in text:
        return {"status": "not announced"}
    return {"status": "unknown"}


def _get(path: str) -> str:
    r = requests.get(SITE + path, headers=HEADERS, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.text


def fetch(today: datetime.date) -> Dict[str, Any]:
    """One full reading. Raises when the calendar cannot be used."""
    q = quarter(today)
    page = _get("/earnings/" + q.lower().replace(" ", "-"))
    as_of = _as_of(page)
    if not as_of or not 0 <= (today - as_of).days <= MAX_AGE_DAYS:
        raise RuntimeError(f"page is dated {as_of or 'nothing'}")
    cal = parse_calendar(page, q)
    if cal is None:
        raise RuntimeError("no calendar on the page")
    out: Dict[str, Dict[str, Any]] = {}
    for sym, slug in {**SLUGS, **NOT_FOLLOWED}.items():
        if slug in cal["dates"]:
            out[sym] = {"status": "announced", "date": cal["dates"][slug].isoformat()}
        elif sym in NOT_FOLLOWED:
            out[sym] = {"status": "unknown"}
        elif cal["complete"]:
            out[sym] = {"status": "not announced"}
        else:
            try:
                own = _get(f"/stocks/{slug}/results-date")
                fresh = _as_of(own)
                ok = fresh and 0 <= (today - fresh).days <= MAX_AGE_DAYS
                out[sym] = parse_company(own, q) if ok else {"status": "unknown"}
            except Exception as exc:
                logger.info("Results date of %s not read: %s", sym, exc)
                out[sym] = {"status": "unknown"}
            time.sleep(0.5)
    return {"ok": True, "source": SOURCE, "quarter": q, "as_of": as_of.isoformat(), "calendar_complete": cal["complete"],
            "read_at": datetime.datetime.now(IST).strftime("%d %b %H:%M"), "stocks": out}


def today_dates() -> Dict[str, Any]:
    """Today's reading (kept for the day). {"ok": False, "error": ...} when the site cannot be read."""
    with _lock:
        day = datetime.datetime.now(IST).date()
        if _cache["day"] == day and _cache["data"] and (_cache["data"]["ok"] or time.time() - _cache["tried"] < RETRY_SECONDS):
            return _cache["data"]
        try:
            data = fetch(day)
        except Exception as exc:
            logger.warning("Results dates not read: %s", exc)
            data = {"ok": False, "source": SOURCE, "error": f"{type(exc).__name__}: {exc}"[:200], "stocks": {}}
        _cache.update(day=day, tried=time.time(), data=data)
        return data


def label(info: Optional[Dict[str, Any]]) -> str:
    """The words shown on a pick."""
    info = info or {}
    if info.get("status") == "announced":
        return "results date " + datetime.date.fromisoformat(info["date"]).strftime("%d %b")
    return "results date not announced yet" if info.get("status") == "not announced" else "results date unknown"
