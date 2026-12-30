"""정리 작업(purge) 안전장치 + 셀프 삭제 API 테스트. IdP는 MockTransport(합성 사용자)."""
import asyncio

import httpx
import pytest

from private_ai import main, purge

ADMIN = "https://kc.test.invalid/admin/realms/private-ai"
TOKEN = "https://kc.test.invalid/realms/private-ai/protocol/openid-connect/token"


def fake_idp(users, count=None, token_status=200):
    def handler(req: httpx.Request):
        if req.url.path.endswith("/token"):
            assert b"grant_type=client_credentials" in req.content
            return httpx.Response(token_status, json={"access_token": "synthetic"})
        assert req.headers["authorization"] == "Bearer synthetic"
        if req.url.path.endswith("/users/count"):
            return httpx.Response(200, json=len(users) if count is None else count)
        first, mx = int(req.url.params["first"]), int(req.url.params["max"])
        return httpx.Response(200, json=[{"id": u} for u in users[first:first + mx]])
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_idp_listing_pages_and_consistency():
    users = [f"u{i}" for i in range(1203)]
    assert purge.idp_user_ids(fake_idp(users), ADMIN, TOKEN, "c", "s", page=500) == set(users)
    with pytest.raises(purge.PurgeAborted):
        purge.idp_user_ids(fake_idp(users, count=1500), ADMIN, TOKEN, "c", "s")
    with pytest.raises(purge.PurgeAborted):
        purge.idp_user_ids(fake_idp([]), ADMIN, TOKEN, "c", "s")
    with pytest.raises(purge.PurgeAborted):
        purge.idp_user_ids(fake_idp(users, token_status=401), ADMIN, TOKEN, "c", "s")


def test_plan_safety_limits():
    owners = {f"o{i}" for i in range(100)}
    assert purge.plan(owners, owners) == set()
    assert purge.plan(owners, owners - {"o1", "o2"}) == {"o1", "o2"}
    # 소수 사용자 환경: 비율이 높아도 절대 수가 작으면 허용
    assert purge.plan({"a", "b"}, {"x"}, max_fraction=0.5, max_owners=20) == {"a", "b"}
    # 대량 삭제(비율·절대 수 모두 초과) 중단 → IdP 오설정으로 전체 삭제되는 사고 방지
    with pytest.raises(purge.PurgeAborted):
        purge.plan(owners, {"o1"}, max_fraction=0.5, max_owners=20)


def test_self_delete_only_own_data(fresh, idp_token, mock_model):
    a, b = idp_token("user-a"), idp_token("user-b")
    for h in (a, a, b):
        sid = fresh.post("/api/v1/sessions", json={}, headers=h).json()["id"]
        fresh.post(f"/api/v1/sessions/{sid}/messages", json={"query": "q"}, headers=h)
    r = fresh.delete("/api/v1/me/data", headers=a)
    assert r.status_code == 200 and r.json() == {"deleted_sessions": 2}
    assert fresh.get("/api/v1/sessions", headers=a).json()["sessions"] == []
    assert len(fresh.get("/api/v1/sessions", headers=b).json()["sessions"]) == 1


def test_self_delete_cancels_jobs_and_rejects_active(fresh, idp_token, monkeypatch):
    async def slow(query, history=None):
        await asyncio.sleep(30)

    monkeypatch.setattr(main, "infer", slow)
    a = idp_token("user-a")
    jid = fresh.post("/api/v1/jobs", json={"query": "long"}, headers=a).json()["id"]
    assert fresh.delete("/api/v1/me/data", headers=a).status_code == 200
    assert fresh.get(f"/api/v1/jobs/{jid}", headers=a).status_code == 404
    assert not main.gate.active_users and not main.gate.lock.locked()
    main.gate.reserve("user-a")  # 동기/스트리밍 요청 진행 중
    assert fresh.delete("/api/v1/me/data", headers=a).status_code == 409
    main.gate.release("user-a", False)


@pytest.fixture
def idp_token(idp):
    return idp
