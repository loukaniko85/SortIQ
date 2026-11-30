"""Offline security regressions: fail-closed auth and SSRF defences."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.app import app
from api.security import safe_post, validate_webhook_url


@pytest.fixture
def client():
    return TestClient(app)


def test_no_key_configured_is_fail_closed(client, monkeypatch):
    monkeypatch.delenv("SORTIQ_API_KEY", raising=False)
    monkeypatch.setenv("SORTIQ_AUTH_DISABLED", "0")
    response = client.get("/api/v1/settings")
    assert response.status_code == 401


def test_auth_requires_valid_key(client, monkeypatch):
    monkeypatch.setenv("SORTIQ_API_KEY", "test-secret")
    monkeypatch.setenv("SORTIQ_AUTH_DISABLED", "0")

    assert client.get("/api/v1/settings").status_code == 401
    assert client.get("/api/v1/settings", headers={"X-Api-Key": "wrong"}).status_code == 403
    assert client.get(
        "/api/v1/settings", headers={"Authorization": "Bearer test-secret"}
    ).status_code == 200
    assert client.get(
        "/api/v1/settings", headers={"X-Api-Key": "test-secret"}
    ).status_code == 200


def test_explicit_opt_out_and_public_health(client, monkeypatch):
    monkeypatch.setenv("SORTIQ_API_KEY", "test-secret")
    monkeypatch.setenv("SORTIQ_AUTH_DISABLED", "1")
    assert client.get("/api/v1/settings").status_code == 200

    monkeypatch.setenv("SORTIQ_AUTH_DISABLED", "0")
    assert client.get("/api/v1/health").status_code == 200


def test_preflight_is_not_blocked_by_auth(client, monkeypatch):
    monkeypatch.setenv("SORTIQ_API_KEY", "test-secret")
    monkeypatch.setenv("SORTIQ_AUTH_DISABLED", "0")
    response = client.options(
        "/api/v1/jobs",
        headers={"Origin": "http://localhost:6080",
                 "Access-Control-Request-Method": "POST"},
    )
    assert response.status_code in (200, 204)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8080/hook",
    "http://[::1]/hook",
    "http://[::ffff:127.0.0.1]/hook",
    "http://[::ffff:169.254.169.254]/latest/meta-data/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/hook",
    "http://100.64.0.1/hook",
    "http://192.0.0.1/hook",
    "file:///etc/passwd",
])
def test_webhook_private_targets_rejected(url):
    with pytest.raises(HTTPException):
        validate_webhook_url(url)


def test_safe_post_never_follows_redirects(monkeypatch):
    from api import security

    calls = []

    class Response:
        url = "https://public.example/hook"
        status_code = 307
        headers = {}

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return Response()

    monkeypatch.setattr(security._requests, "post", fake_post)
    monkeypatch.setattr(security, "_check_url", lambda url: url)

    with pytest.raises(ValueError, match="redirect"):
        security.safe_post("https://public.example/hook")
    assert calls[0][1]["allow_redirects"] is False
