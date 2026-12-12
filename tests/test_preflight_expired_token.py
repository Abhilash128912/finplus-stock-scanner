"""/api/preflight must not crash (HTTP 500) when the broker token is expired."""
import sys
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from fastapi.testclient import TestClient
from src.api import server


def test_preflight_reports_red_when_token_expired():
    auth = server.scheduler.indmoney_feed.auth_client

    def boom(*a, **k):
        raise Exception("Current access token is expired and auto_refresh failed.")

    with patch.object(auth, "get_valid_token", side_effect=boom):
        data = server.compute_preflight_status()
        broker = next(i for i in data["items"] if i["id"] == "broker_token")
        assert broker["status"] == "RED"
        resp = TestClient(server.app).get("/api/preflight")
        assert resp.status_code == 200
        assert any("Broker Session" in line for line in resp.json()["lines"])
