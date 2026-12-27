"""Company results dates: read from the calendar page, never guessed."""
import datetime
import json

import pytest

from src.btst import engine as E
from src.btst import results_dates as R

DAY = datetime.date(2026, 12, 25)


def page(items, total=None, q="Q3 FY27", as_of="25 Dec 2026"):
    block = {"@context": "x", "@graph": [{"@type": "ItemList", "name": f"{q} results dates",
             "numberOfItems": len(items) if total is None else total,
             "itemListElement": [{"url": f"https://www.arthneeti.com/stocks/{s}/results-date", "name": f"X {q} results {d}"}
                                 for s, d in items]}]}
    return f'<script type="application/ld+json">{json.dumps(block)}</script><p>As of <!-- --><b>{as_of}</b></p>'


def own(text, as_of="25 Dec 2026"):
    return f"<p>Co <b>{text}</b></p> As of <i>{as_of}</i>"


@pytest.fixture()
def site(monkeypatch):
    pages, asked = {}, []

    def get(path):
        asked.append(path)
        if path not in pages:
            raise RuntimeError("HTTP 404")
        return pages[path]
    monkeypatch.setattr(R, "_get", get)
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    monkeypatch.setattr(R, "_cache", {"day": None, "tried": 0.0, "data": None})
    return pages, asked


@pytest.mark.parametrize("day,q", [((2026, 12, 25), "Q3 FY27"), ((2027, 1, 5), "Q3 FY27"), ((2027, 2, 14), "Q3 FY27"),
                                   ((2027, 2, 15), "Q4 FY27"), ((2027, 5, 31), "Q1 FY28"), ((2027, 8, 15), "Q2 FY28"),
                                   ((2027, 11, 15), "Q3 FY28")])
def test_the_next_quarter_is_asked_for(day, q):
    assert R.quarter(datetime.date(*day)) == q


def test_full_calendar_gives_dates_and_not_announced_in_one_request(site):
    pages, asked = site
    pages["/earnings/q3-fy27"] = page([("tata-consultancy-services-ltd", "12 Jan 2027"), ("canara-ltd", "11 Jan 2027")])
    s = R.fetch(DAY)["stocks"]
    assert s["TCS"] == {"status": "announced", "date": "2027-01-12"}
    assert s["RELIANCE"] == {"status": "not announced"}
    assert s["MCX"] == {"status": "unknown"}                 # the site has no current notices for it
    assert asked == ["/earnings/q3-fy27"]


def test_a_calendar_cut_short_is_not_read_as_not_announced(site):
    pages, asked = site
    pages["/earnings/q3-fy27"] = page([("tata-consultancy-services-ltd", "12 Jan 2027")], total=2742)
    pages["/stocks/infosys-ltd/results-date"] = own("will announce its Q3 FY27 results on 13 Jan 2027 (notice)")
    pages["/stocks/titan-company-ltd/results-date"] = own("has not announced its Q3 FY27 results date yet.")
    pages["/stocks/trent-ltd/results-date"] = own("has not announced its Q3 FY27 results date yet.", "01 Dec 2026")
    s = R.fetch(DAY)["stocks"]
    assert s["TCS"]["date"] == "2027-01-12" and s["INFY"]["date"] == "2027-01-13"
    assert s["TITAN"]["status"] == "not announced"
    assert s["TRENT"]["status"] == s["RELIANCE"]["status"] == s["MCX"]["status"] == "unknown"      # old page, no page


@pytest.mark.parametrize("bad", [page([], as_of="01 Dec 2026"), page([], q="Q2 FY27"), "<p>As of 25 Dec 2026</p>", "Just a moment..."])
def test_an_old_or_different_page_is_not_used(site, bad):
    site[0]["/earnings/q3-fy27"] = bad
    with pytest.raises(RuntimeError):
        R.fetch(DAY)


def test_one_reading_a_day_and_a_failure_waits_ten_minutes(site, monkeypatch):
    pages, asked = site
    assert R.today_dates()["ok"] is False and R.today_dates()["ok"] is False
    assert len(asked) == 1
    monkeypatch.setattr(R, "fetch", lambda d: asked.append("again") or {"ok": True, "stocks": {}})
    R._cache["tried"] -= R.RETRY_SECONDS + 1
    assert R.today_dates()["ok"] and R.today_dates()["ok"] and len(asked) == 2


def test_words_on_a_pick():
    assert R.label({"status": "announced", "date": "2027-01-12"}) == "results date 12 Jan"
    assert R.label({"status": "not announced"}) == "results date not announced yet"
    assert R.label(None) == R.label({"status": "unknown"}) == "results date unknown"


def test_every_stock_has_a_page_name():
    assert set(R.SLUGS) | set(R.NOT_FOLLOWED) == set(E.UNIVERSE) - E.INDEX_SYMBOLS


# ---- on the picks
def _engine(monkeypatch, reading, nse=None):
    e = E.BTSTEngine(lambda: None, lambda s: None, lambda s: [], lambda: [])
    e.nse.get = lambda *a, **k: nse
    monkeypatch.setattr(R, "today_dates", lambda: reading)
    for name, value in (("daily_bars", []), ("chain", {"strikes": [], "source": "broker"}), ("futures", {}),
                        ("news", {"count": 0, "score": 0, "headlines": []})):
        monkeypatch.setattr(e, name, lambda *a, v=value: v)
    return e


def _reading(days_ahead):
    d = datetime.datetime.now(E.IST).date() + datetime.timedelta(days=days_ahead)
    return {"ok": True, "as_of": "2026-12-25", "stocks": {"TCS": {"status": "announced", "date": d.isoformat()},
                                                          "LT": {"status": "not announced"}, "MCX": {"status": "unknown"}}}


def test_results_inside_the_window_are_flagged_and_later_ones_only_shown(monkeypatch):
    ctx = {"regime": "UPTREND", "vix": 14, "sectors": {}}
    today = datetime.datetime.now(E.IST).date()
    near, far = _engine(monkeypatch, _reading(3)), None
    ev = near.events()
    assert near.events_ok and list(ev) == ["TCS"] and "company results" in ev["TCS"][0]
    r = near.analyse("TCS", {"lot": 100, "rows": []}, ctx, ev, today)
    assert any("event in holding window" in f for f in r["flags"]) and r["results_date"].startswith("results date ")
    assert near.analyse("LT", {"lot": 100, "rows": []}, ctx, ev, today)["results_date"] == "results date not announced yet"
    assert near.analyse("MCX", {"lot": 100, "rows": []}, ctx, ev, today)["results_date"] == "results date unknown"
    far = _engine(monkeypatch, _reading(20))
    assert far.events() == {}


def test_nothing_read_means_unknown_and_is_reported_missing(monkeypatch):
    e = _engine(monkeypatch, {"ok": False, "stocks": {}})
    assert e.events() == {} and not e.events_ok
    r = e.analyse("TCS", {"lot": 100, "rows": []}, {"regime": None, "sectors": {}}, {}, datetime.date.today())
    assert r["results_date"] == "results date unknown" and r["results_source"] == "NO DATA"


def test_nse_and_the_calendar_do_not_flag_the_same_results_twice(monkeypatch):
    d = datetime.datetime.now(E.IST).date() + datetime.timedelta(days=3)
    e = _engine(monkeypatch, _reading(3), nse=[{"symbol": "TCS", "purpose": "Financial Results", "date": d.strftime("%d-%b-%Y")}])
    assert len(e.events()["TCS"]) == 1


def test_the_journal_reason_starts_with_the_results_date():
    row = {"symbol": "TCS", "strike": {"pick": {"scrip_code": "NFO_1", "premium": 20.0, "type": "CE", "custom": "TCS 27 JAN 4000 CE"}},
           "results_date": "results date 12 Jan", "notes": ["above EMA20"], "oi_notes": []}
    assert E.journal_pick(row)["reason"] == "BTST CE | results date 12 Jan; above EMA20"
