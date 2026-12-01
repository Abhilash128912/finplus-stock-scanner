"""Shared token architecture (v2.8): the scanner is always a CLIENT of the Personal Finance keeper.
It never logs in, never broadcasts, and no longer serves tokens to other apps."""
import pytest

from finplus_core.auth.indmoney_client import INDMoneyAuthClient, INDMoneyAuthError


def test_default_role_is_client_even_with_credentials(monkeypatch, tmp_path):
    monkeypatch.delenv("INDMONEY_AUTH_ROLE", raising=False)
    monkeypatch.setenv("INDMONEY_TOTP_SECRET", "JBSWY3DPEHPK3PXP")
    monkeypatch.setenv("INDMONEY_CLIENT_ID", "x")
    monkeypatch.setenv("INDMONEY_MPIN", "1234")
    c = INDMoneyAuthClient(env_file_path=tmp_path / ".env", token_file_path=tmp_path / "t.json")
    assert c.auth_role == "client"
    assert c.peer_urls == []
    assert c.master_url.startswith("https://finplus-personal-finance")


def test_client_never_logs_in(monkeypatch, tmp_path):
    monkeypatch.delenv("INDMONEY_AUTH_ROLE", raising=False)
    monkeypatch.setenv("ADMIN_TOKEN", "k")
    c = INDMoneyAuthClient(env_file_path=tmp_path / ".env", token_file_path=tmp_path / "t.json")
    monkeypatch.setattr(c, "_fetch_token_from_master", lambda: None)
    monkeypatch.setattr(c, "_execute_token_request", lambda *a, **k: pytest.fail("client must not log in"))
    with pytest.raises(INDMoneyAuthError):
        c.generate_fresh_token()


def test_no_admin_token_means_no_master_fetch(monkeypatch, tmp_path):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    c = INDMoneyAuthClient(env_file_path=tmp_path / ".env", token_file_path=tmp_path / "t.json")
    assert c._fetch_token_from_master() is None


def test_retired_token_endpoints_are_gone():
    from fastapi.testclient import TestClient
    from src.api.server import app
    client = TestClient(app)
    assert client.get("/api/auth/token").status_code in (401, 404)
    assert client.post("/api/admin/set-token", json={"token": "x" * 30}).status_code in (401, 404, 405)
