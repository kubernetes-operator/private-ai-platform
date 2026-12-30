"""공용 fixture. 모든 사용자/토큰/키는 테스트 중 생성되는 synthetic 값이다."""
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from private_ai import main

ISSUER = "https://id.test.invalid/realms/private-ai"
JWKS = ISSUER + "/protocol/openid-connect/certs"


class FakeJWKClient:
    """PyJWKClient 대체: 네트워크 없이 고정 공개키 반환."""

    def __init__(self, public_key):
        self.public_key = public_key

    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": self.public_key})()


@pytest.fixture(scope="session")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def idp(monkeypatch, signing_key):
    """synthetic IdP: 실제 principal() 검증 경로를 그대로 사용한다."""
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("OIDC_JWKS_URL", JWKS)
    monkeypatch.delenv("OIDC_USERINFO_URL", raising=False)
    monkeypatch.setitem(main._jwks, JWKS, FakeJWKClient(signing_key.public_key()))

    def token(sub, roles=("user",), **override):
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": "private-ai-api", "azp": "private-ai-desktop", "typ": "Bearer",
                  "sub": sub, "iat": now, "exp": now + 300, "realm_access": {"roles": list(roles)}}
        claims.update(override)
        return {"Authorization": "Bearer " + jwt.encode(claims, signing_key, algorithm="RS256")}

    return token


@pytest.fixture
def fresh(monkeypatch):
    """테스트마다 queue/session/job 상태 초기화."""
    monkeypatch.setattr(main, "gate", main.Gate())
    monkeypatch.setattr(main, "sessions", main.SessionStore())
    monkeypatch.setattr(main, "jobs", main.JobStore())
    monkeypatch.setattr(main, "revocation", main.RevocationCache())
    main.app.dependency_overrides.clear()
    with TestClient(main.app) as c:
        yield c
    main.app.dependency_overrides.clear()


@pytest.fixture
def mock_model(monkeypatch):
    """Ollama 대체. 받은 messages를 기록해 session 간 context 혼입 여부를 검증한다."""
    calls = []

    async def fake(query, history=None):
        calls.append({"query": query, "history": history or []})
        return {"model": "gemma4:e2b", "answer": f"answer-{len(calls)}", "sources": [], "done_reason": "stop"}

    monkeypatch.setattr(main, "infer", fake)
    return calls
