from unittest.mock import patch


def test_only_preflight_and_holiday_reach_phone_by_default(monkeypatch):
    monkeypatch.setenv("PHONE_MARKET_UPDATES", "0")
    from src.notifications import ntfy_dispatcher as nd
    d = nd.NTFYDispatcher()
    sent = []
    with patch.object(nd, "relay_via_journal", lambda t, m, p=3: sent.append(t) or True), \
         patch.object(nd.requests, "post", side_effect=AssertionError("no direct ntfy")):
        d.send_30m_shortlist_pulse({}, force=True)
        d.send_watch_alert("TCS", "range", 0.2, 1.5)
    assert not any(t for t in sent if "Preflight" not in t and "Market Closed" not in t)
