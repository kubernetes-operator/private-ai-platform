"""사용자 A/B 데이터 격리 및 IDOR 테스트 (실제 RS256 토큰 검증 경로 사용)."""
import uuid


def test_end_to_end_token_roles(fresh, idp):
    assert fresh.get("/api/v1/me", headers=idp("user-a")).json() == {"sub": "user-a", "roles": ["user"]}
    # 알 수 없는 역할만 있는 토큰은 403
    assert fresh.get("/api/v1/me", headers=idp("x", roles=["offline_access"])).status_code == 403
    # 다른 issuer/audience/client는 401
    assert fresh.get("/api/v1/me", headers=idp("x", iss="https://evil.invalid")).status_code == 401
    assert fresh.get("/api/v1/me", headers=idp("x", aud="other-api")).status_code == 401
    assert fresh.get("/api/v1/me", headers=idp("x", azp="other-client")).status_code == 401
    assert fresh.get("/api/v1/me", headers=idp("x", typ="Refresh")).status_code == 401
    assert fresh.get("/api/v1/me", headers=idp("")).status_code == 401


def test_alg_none_and_hs256_rejected(fresh, idp, signing_key):
    import jwt as pyjwt
    claims = {"iss": "https://id.test.invalid/realms/private-ai", "aud": "private-ai-api", "azp": "private-ai-desktop",
              "typ": "Bearer", "sub": "attacker", "iat": 1, "exp": 9999999999, "realm_access": {"roles": ["system-admin"]}}
    none_tok = pyjwt.encode(claims, None, algorithm="none")
    assert fresh.get("/api/v1/me", headers={"Authorization": "Bearer " + none_tok}).status_code == 401
    hs_tok = pyjwt.encode(claims, "guessable-secret-value-for-test-only-32b", algorithm="HS256")
    assert fresh.get("/api/v1/me", headers={"Authorization": "Bearer " + hs_tok}).status_code == 401


def test_session_owner_isolation(fresh, idp, mock_model):
    a, b = idp("user-a"), idp("user-b")
    sa = fresh.post("/api/v1/sessions", json={"title": "synthetic A"}, headers=a).json()["id"]
    sb = fresh.post("/api/v1/sessions", json={}, headers=b).json()["id"]
    assert fresh.post(f"/api/v1/sessions/{sa}/messages", json={"query": "A-only secret fixture"}, headers=a).status_code == 200

    # B는 A의 session을 조회/수정/삭제/메시지추가 모두 불가하며 존재 여부도 알 수 없다(404)
    for method, path, body in [("get", f"/api/v1/sessions/{sa}", None), ("delete", f"/api/v1/sessions/{sa}", None),
                               ("post", f"/api/v1/sessions/{sa}/messages", {"query": "steal"})]:
        r = fresh.request(method.upper(), path, json=body, headers=b)
        assert r.status_code == 404, (method, path)
    missing = str(uuid.uuid4())
    assert fresh.get(f"/api/v1/sessions/{missing}", headers=b).json() == fresh.get(f"/api/v1/sessions/{sa}", headers=b).json()

    # 목록은 본인 것만
    assert [s["id"] for s in fresh.get("/api/v1/sessions", headers=b).json()["sessions"]] == [sb]
    assert [s["id"] for s in fresh.get("/api/v1/sessions", headers=a).json()["sessions"]] == [sa]

    # 관리자 역할도 타인 session 접근 불가
    admin = idp("admin-1", roles=["system-admin", "security-admin"])
    assert fresh.get(f"/api/v1/sessions/{sa}", headers=admin).status_code == 404
    assert fresh.get("/api/v1/sessions", headers=admin).json()["sessions"] == []

    # B 대화 context에 A 내용이 섞이지 않는다
    fresh.post(f"/api/v1/sessions/{sb}/messages", json={"query": "B question"}, headers=b)
    assert all("A-only secret fixture" not in m["content"] for m in mock_model[-1]["history"])
    assert mock_model[-1]["history"] == []


def test_session_history_used_and_deleted(fresh, idp, mock_model):
    a = idp("user-a")
    sid = fresh.post("/api/v1/sessions", json={}, headers=a).json()["id"]
    fresh.post(f"/api/v1/sessions/{sid}/messages", json={"query": "first"}, headers=a)
    fresh.post(f"/api/v1/sessions/{sid}/messages", json={"query": "second"}, headers=a)
    assert [m["content"] for m in mock_model[-1]["history"]] == ["first", "answer-1"]
    detail = fresh.get(f"/api/v1/sessions/{sid}", headers=a).json()
    assert detail["message_count"] == 4 and detail["title"] == "first"
    assert fresh.delete(f"/api/v1/sessions/{sid}", headers=a).status_code == 204
    assert fresh.get(f"/api/v1/sessions/{sid}", headers=a).status_code == 404


def test_session_limits_and_bad_ids(fresh, idp, monkeypatch):
    from private_ai import main
    monkeypatch.setattr(main, "sessions", main.SessionStore(max_sessions=2))
    a = idp("user-a")
    assert fresh.post("/api/v1/sessions", json={}, headers=a).status_code == 201
    assert fresh.post("/api/v1/sessions", json={}, headers=a).status_code == 201
    assert fresh.post("/api/v1/sessions", json={}, headers=a).status_code == 409
    # 다른 사용자 한도는 별개
    assert fresh.post("/api/v1/sessions", json={}, headers=idp("user-b")).status_code == 201
    # 비 UUID, owner 필드 주입 거부
    assert fresh.get("/api/v1/sessions/../../etc", headers=a).status_code == 404
    assert fresh.get("/api/v1/sessions/not-a-uuid", headers=a).status_code == 422
    assert fresh.post("/api/v1/sessions", json={"owner": "user-b"}, headers=a).status_code == 422


def test_job_owner_isolation(fresh, idp, mock_model):
    a, b = idp("user-a"), idp("user-b")
    job = fresh.post("/api/v1/jobs", json={"query": "job fixture"}, headers=a)
    assert job.status_code == 202
    jid = job.json()["id"]
    assert fresh.get(f"/api/v1/jobs/{jid}", headers=b).status_code == 404
    assert fresh.delete(f"/api/v1/jobs/{jid}", headers=b).status_code == 404
    # B session을 A job에 연결할 수 없다
    sb = fresh.post("/api/v1/sessions", json={}, headers=b).json()["id"]
    assert fresh.post("/api/v1/jobs", json={"query": "x", "session_id": sb}, headers=a).status_code == 404


def test_queue_status_hides_other_subjects(fresh, idp):
    body = fresh.get("/api/v1/queue", headers=idp("user-a")).json()
    assert set(body) == {"running", "waiting", "capacity", "my_position"}
    assert "user" not in str(body)
