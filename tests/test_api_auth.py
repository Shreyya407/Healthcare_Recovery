"""Tests for the optional Cognito JWT guard on the Lane B Operator API.

No real Cognito calls are made. A local RSA key stands in for the JWKS.
"""

from __future__ import annotations

import time

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from api import auth  # noqa: E402
from api.main import app  # noqa: E402

client = TestClient(app)

REGION = "ap-south-1"
POOL_ID = "ap-south-1_testpool"
CLIENT_ID = "test-client-id"


def _set_auth(monkeypatch, required: bool, *, configured: bool = True) -> None:
    monkeypatch.setenv("AUTH_REQUIRED", "true" if required else "false")
    if configured:
        monkeypatch.setenv("COGNITO_REGION", REGION)
        monkeypatch.setenv("COGNITO_USER_POOL_ID", POOL_ID)
        monkeypatch.setenv("COGNITO_CLIENT_ID", CLIENT_ID)
    else:
        for name in ("COGNITO_REGION", "COGNITO_USER_POOL_ID", "COGNITO_CLIENT_ID"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def rsa_keys():
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


def _make_token(private_key, *, token_use="id", aud=CLIENT_ID, client_id=CLIENT_ID, exp_offset=300):
    import jwt

    now = int(time.time())
    claims = {
        "sub": "user-123",
        "iss": f"https://cognito-idp.{REGION}.amazonaws.com/{POOL_ID}",
        "token_use": token_use,
        "exp": now + exp_offset,
        "iat": now,
        "username": "operator",
    }
    if token_use == "id":
        claims["aud"] = aud
    else:
        claims["client_id"] = client_id
    return jwt.encode(claims, private_key, algorithm="RS256")


class _FakeSigningKey:
    def __init__(self, key):
        self.key = key


class _FakeJwksClient:
    def __init__(self, public_key):
        self._public_key = public_key

    def get_signing_key_from_jwt(self, token):
        return _FakeSigningKey(self._public_key)


@pytest.fixture
def fake_jwks(monkeypatch, rsa_keys):
    _, public_key = rsa_keys
    monkeypatch.setattr(auth, "_jwks_client", lambda region, pool_id: _FakeJwksClient(public_key))


def test_health_stays_open_when_auth_required(monkeypatch):
    _set_auth(monkeypatch, True)
    resp = client.get("/health")
    assert resp.status_code == 200


def test_api_routes_work_when_auth_required_false(monkeypatch):
    _set_auth(monkeypatch, False)
    resp = client.get("/api/metrics/summary")
    assert resp.status_code == 200
    assert resp.json()["patients"] == 1133


def test_api_route_without_token_is_rejected_when_auth_required(monkeypatch):
    _set_auth(monkeypatch, True)
    resp = client.get("/api/metrics/summary")
    assert resp.status_code == 401
    assert "bearer" in resp.headers.get("www-authenticate", "").lower()


def test_invalid_token_is_rejected_when_auth_required(monkeypatch):
    _set_auth(monkeypatch, True)
    resp = client.get(
        "/api/pipelines/status",
        headers={"Authorization": "Bearer not-a-real-jwt"},
    )
    assert resp.status_code == 401


def test_missing_cognito_config_returns_503(monkeypatch):
    _set_auth(monkeypatch, True, configured=False)
    resp = client.get("/api/evaluation/replay")
    assert resp.status_code == 503


def test_valid_id_token_is_accepted(monkeypatch, rsa_keys, fake_jwks):
    _set_auth(monkeypatch, True)
    private_key, _ = rsa_keys
    token = _make_token(private_key, token_use="id")
    resp = client.get("/api/metrics/summary", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200


def test_valid_access_token_is_accepted(monkeypatch, rsa_keys, fake_jwks):
    _set_auth(monkeypatch, True)
    private_key, _ = rsa_keys
    token = _make_token(private_key, token_use="access")
    resp = client.get("/api/audit", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200


def test_wrong_audience_is_rejected(monkeypatch, rsa_keys, fake_jwks):
    _set_auth(monkeypatch, True)
    private_key, _ = rsa_keys
    token = _make_token(private_key, token_use="id", aud="some-other-client")
    resp = client.get("/api/metrics/summary", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_expired_token_is_rejected(monkeypatch, rsa_keys, fake_jwks):
    _set_auth(monkeypatch, True)
    private_key, _ = rsa_keys
    token = _make_token(private_key, token_use="id", exp_offset=-60)
    resp = client.get("/api/metrics/summary", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_privacy_gate_still_blocks_with_auth_enabled(monkeypatch, rsa_keys, fake_jwks):
    _set_auth(monkeypatch, True)
    private_key, _ = rsa_keys
    token = _make_token(private_key, token_use="id")
    resp = client.post(
        "/api/recovery/simulate",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "failure_type": "processing_error",
            "urgency": "P0",
            "has_phi": True,
            "destination_approved": False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["privacy"]["decision"] == "BLOCKED"
    assert body["recovery"]["delivered"] is False
