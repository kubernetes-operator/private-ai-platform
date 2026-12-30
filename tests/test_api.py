import asyncio
import time
from pathlib import Path
import json
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from fastapi import HTTPException
from private_ai import main

@pytest.fixture
def client():
    main.app.dependency_overrides.clear()
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()

def login(roles):
    main.app.dependency_overrides[main.principal] = lambda: main.Principal(sub="test-user", roles=set(roles))

def test_auth_required(client):
    assert client.get("/api/v1/me").status_code == 401
    assert client.get("/healthz").status_code == 200

def test_no_external_mode(client, monkeypatch):
    login(["user"])
    monkeypatch.setenv("AI_MODE","controlled")
    assert client.post("/api/v1/query",json={"query":"test"}).status_code == 503

def test_untrusted_fields(client):
    login(["user"])
    assert client.post("/api/v1/query",json={"query":"test","url":"https://example.com"}).status_code == 422
    assert client.post("/api/v1/query",json={"mode":"search","query":"test"}).status_code == 422

def test_version_role_and_data(client, tmp_path, monkeypatch):
    path=tmp_path/"releases.json"
    path.write_text(json.dumps({"collected_at":"2026-12-01T00:00:00+00:00", "releases":[], "errors":[]}))
    monkeypatch.setenv("AI_SNAPSHOT",str(path))
    login(["user"])
    assert client.post("/api/v1/query",json={"mode":"version","query":"test"}).status_code == 403
    login(["engineer"])
    assert client.post("/api/v1/query",json={"mode":"version","query":"test"}).status_code == 200
    path.unlink()
    assert client.post("/api/v1/query",json={"mode":"version","query":"test"}).status_code == 503

def test_chat_mock(client, monkeypatch):
    login(["user"])
    async def fake(query): return {"answer":"mock", "sources":[]}
    monkeypatch.setattr(main,"infer",fake)
    monkeypatch.setattr(main,"gate",main.Gate())
    assert client.post("/api/v1/query",json={"query":"test"}).json()["answer"] == "mock"

def test_queue(monkeypatch):
    monkeypatch.setenv("AI_MAX_QUEUE","0")
    async def run():
        g=main.Gate(); started=asyncio.Event(); release=asyncio.Event()
        async def f(): started.set(); await release.wait(); return 1
        t=asyncio.create_task(g.execute("a",f)); await started.wait()
        for sub in ["a","b"]:
            with pytest.raises(HTTPException) as exc: await g.execute(sub,f)
            assert exc.value.status_code==429
        release.set(); assert await t==1; assert not g.active_users
    asyncio.run(run())

def test_cancel_cleanup():
    async def run():
        g=main.Gate(); started=asyncio.Event()
        async def f(): started.set(); await asyncio.sleep(60)
        t=asyncio.create_task(g.execute("a",f)); await started.wait(); t.cancel()
        with pytest.raises(asyncio.CancelledError): await t
        assert not g.active_users
    asyncio.run(run())

@pytest.mark.parametrize("change", [{}, {"aud":"wrong"}, {"iss":"wrong"}, {"azp":"wrong"}, {"typ":"ID"}, {"exp":1}])
def test_jwt(change):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    now=int(time.time())
    claims={"iss":"https://id.local/realms/private-ai","aud":"private-ai-api","azp":"private-ai-desktop","typ":"Bearer","sub":"a","iat":now,"exp":now+300,"realm_access":{"roles":["user"]}}
    claims.update(change)
    token=jwt.encode(claims,key,algorithm="RS256")
    args=(token,key.public_key(),"https://id.local/realms/private-ai","private-ai-api","private-ai-desktop")
    if change:
        with pytest.raises(jwt.InvalidTokenError): main.decode_access_token(*args)
    else: assert main.decode_access_token(*args).sub=="a"

@pytest.mark.parametrize('role', [[], ['unknown']])
def test_unknown_roles_in_token(role):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    now=int(time.time())
    claims={'iss':'https://id.local/realms/private-ai','aud':'private-ai-api','azp':'private-ai-desktop','typ':'Bearer','sub':'a','iat':now,'exp':now+300,'realm_access':{'roles':role}}
    token=jwt.encode(claims,key,algorithm='RS256')
    p=main.decode_access_token(token,key.public_key(),claims['iss'],claims['aud'],claims['azp'])
    assert not p.roles


def test_invalid_signature():
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    other=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    now=int(time.time())
    claims={'iss':'https://id.local/realms/private-ai','aud':'private-ai-api','azp':'private-ai-desktop','typ':'Bearer','sub':'a','iat':now,'exp':now+300}
    with pytest.raises(jwt.InvalidSignatureError):
        main.decode_access_token(jwt.encode(claims,key,algorithm='RS256'),other.public_key(),claims['iss'],claims['aud'],claims['azp'])
