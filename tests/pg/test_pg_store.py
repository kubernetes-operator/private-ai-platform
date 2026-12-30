"""PostgreSQL RLS 세션 저장소 테스트 (opt-in: `make test-pg`).

로컬 docker의 postgres:18.7 임시 컨테이너를 띄우고 deploy/sql 초기화 스크립트를 그대로 사용한다.
컨테이너 비밀번호는 테스트 중 임의 생성되는 일회용 값이며 출력하지 않고 테스트 후 컨테이너를 삭제한다.
"""
import os
import secrets
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg_pool import ConnectionPool  # noqa: E402

from private_ai import main  # noqa: E402
from private_ai.sessions import LimitExceeded, NotFound  # noqa: E402
from private_ai.sessions_pg import PgSessionStore  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.getenv("AI_TEST_PG_IMAGE", "postgres:18.7")
def _image_available():
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0


# 네트워크에서 이미지를 받지 않는다: 로컬에 승인된 이미지가 있을 때만 실행
pytestmark = pytest.mark.skipif(not _image_available(), reason=f"docker image {IMAGE} not available locally")


@pytest.fixture(scope="module")
def pg():
    su_pw, app_pw, pg_pw = (secrets.token_urlsafe(24) for _ in range(3))
    name = f"pai-test-pg-{secrets.token_hex(4)}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "bridge",
                    "-e", f"POSTGRES_PASSWORD={su_pw}", "-e", f"PAI_APP_PASSWORD={app_pw}", "-e", f"PAI_PURGER_PASSWORD={pg_pw}",
                    "-v", f"{ROOT / 'deploy/sql'}:/docker-entrypoint-initdb.d:ro",
                    "-p", "127.0.0.1::5432", IMAGE], check=True, capture_output=True)
    try:
        port = subprocess.run(["docker", "port", name, "5432/tcp"], check=True, capture_output=True, text=True).stdout.split(":")[-1].strip()
        app = f"host=127.0.0.1 port={port} dbname=pai user=pai_app password={app_pw} connect_timeout=2"
        su = f"host=127.0.0.1 port={port} dbname=pai user=postgres password={su_pw} connect_timeout=2"
        purger = f"host=127.0.0.1 port={port} dbname=pai user=pai_purger password={pg_pw} connect_timeout=2"
        deadline = time.time() + 60
        while True:
            try:
                with psycopg.connect(app) as c:
                    c.execute("SELECT 1 FROM pai.sessions LIMIT 1")
                break
            except psycopg.Error:
                if time.time() > deadline:
                    logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr[-2000:]
                    raise RuntimeError("postgres not ready: " + logs.replace(su_pw, "***").replace(app_pw, "***").replace(pg_pw, "***"))
                time.sleep(1)
        yield {"app": app, "su": su, "purger": purger}
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@pytest.fixture
def store(pg):
    with psycopg.connect(pg["su"], autocommit=True) as c:
        c.execute("TRUNCATE pai.messages, pai.sessions")
    pool = ConnectionPool(pg["app"], min_size=1, max_size=1, open=True, kwargs={"autocommit": True})
    yield PgSessionStore(pool=pool, max_sessions=3, max_messages=4)
    pool.close()


def test_role_has_no_bypass(pg):
    with psycopg.connect(pg["app"]) as c:
        r = c.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user").fetchone()
        assert r == (False, False)
        owner = c.execute("SELECT tableowner FROM pg_tables WHERE schemaname='pai' AND tablename='sessions'").fetchone()[0]
        assert owner == "pai_owner"
        forced = c.execute("SELECT relforcerowsecurity FROM pg_class WHERE oid='pai.sessions'::regclass").fetchone()[0]
        assert forced


def test_crud_and_history(store):
    s = store.create("user-a", "t")
    store.append_exchange("user-a", s.id, "q1", "a1")
    assert [m.content for m in store.get("user-a", s.id).messages] == ["q1", "a1"]
    assert store.history("user-a", s.id, 100) == [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}]
    assert store.list("user-a")[0].summary()["message_count"] == 2
    with pytest.raises(LimitExceeded):
        store.append_exchange("user-a", s.id, "q2", "a2") or store.append_exchange("user-a", s.id, "q3", "a3")
    store.delete("user-a", s.id)
    with pytest.raises(NotFound):
        store.get("user-a", s.id)


def test_app_level_isolation(store):
    s = store.create("user-a")
    for op in (lambda: store.get("user-b", s.id), lambda: store.delete("user-b", s.id),
               lambda: store.append_exchange("user-b", s.id, "x", "y")):
        with pytest.raises(NotFound):
            op()
    assert store.list("user-b") == []
    for _ in range(2):
        store.create("user-a")
    with pytest.raises(LimitExceeded):
        store.create("user-a")
    store.create("user-b")  # 한도는 사용자별


def test_rls_blocks_raw_sql_even_with_wrong_conditions(pg, store):
    """애플리케이션 조건을 빼먹은 쿼리라도 DB RLS가 타인 행을 숨기는지 검증."""
    s = store.create("user-a")
    store.append_exchange("user-a", s.id, "A-secret-fixture", "ans")
    with psycopg.connect(pg["app"], autocommit=True) as c:
        # 컨텍스트 미설정 → 0행
        assert c.execute("SELECT count(*) FROM pai.sessions").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM pai.messages").fetchone()[0] == 0
        with c.transaction():
            c.execute("SELECT set_config('pai.sub', 'user-b', true)")
            assert c.execute("SELECT count(*) FROM pai.messages").fetchone()[0] == 0
            assert c.execute("UPDATE pai.sessions SET title='x'").rowcount == 0
            assert c.execute("DELETE FROM pai.messages").rowcount == 0
        # B가 A session에 메시지 삽입 시도 → RLS WITH CHECK 위반
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with c.transaction():
                c.execute("SELECT set_config('pai.sub', 'user-b', true)")
                c.execute("INSERT INTO pai.messages (session_id, owner_sub, role, content) VALUES (%s,'user-b','user','x')", (uuid.UUID(s.id),))
        # A 컨텍스트에서 owner를 B로 바꾸려는 시도 → 거부(컬럼 권한 또는 RLS)
        with pytest.raises(psycopg.Error):
            with c.transaction():
                c.execute("SELECT set_config('pai.sub', 'user-a', true)")
                c.execute("UPDATE pai.sessions SET owner_sub='user-b'")
        # SET LOCAL은 트랜잭션 종료 후 해제 → 같은 연결 재사용 시 누출 없음
        with c.transaction():
            c.execute("SELECT set_config('pai.sub', 'user-a', true)")
            assert c.execute("SELECT count(*) FROM pai.sessions").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM pai.sessions").fetchone()[0] == 0
        # DDL/권한 상승 불가
        with pytest.raises(psycopg.Error):
            with c.transaction():
                c.execute("ALTER TABLE pai.sessions DISABLE ROW LEVEL SECURITY")


def test_api_with_postgres_backend(pg, store, idp, mock_model, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "sessions", store)
    monkeypatch.setattr(main, "gate", main.Gate())
    with TestClient(main.app) as client:
        a, b = idp("user-a"), idp("user-b")
        sid = client.post("/api/v1/sessions", json={}, headers=a).json()["id"]
        assert client.post(f"/api/v1/sessions/{sid}/messages", json={"query": "pg q"}, headers=a).status_code == 200
        assert client.get(f"/api/v1/sessions/{sid}", headers=b).status_code == 404
        assert client.get(f"/api/v1/sessions/{sid}", headers=a).json()["message_count"] == 2
        assert client.get("/api/v1/sessions", headers=b).json()["sessions"] == []
        assert client.delete(f"/api/v1/sessions/{sid}", headers=a).status_code == 204


def test_pool_connection_reuse_does_not_leak_subject(store):
    """pool 크기 1: user-a 작업 직후 같은 물리 연결에서 컨텍스트 없는 조회는 0행이어야 한다."""
    store.create("user-a")
    with store.pool.connection() as c:
        assert c.execute("SELECT current_setting('pai.sub', true)").fetchone()[0] in (None, "")
        assert c.execute("SELECT count(*) FROM pai.sessions").fetchone()[0] == 0
    assert store.list("user-b") == []


# ---------------------------------------------------------------- purger (삭제 계정/만료 정리)
def test_purger_least_privilege(pg, store):
    s = store.create("user-a", "secret title")
    store.append_exchange("user-a", s.id, "A-secret-fixture", "ans")
    with psycopg.connect(pg["purger"], autocommit=True) as c:
        r = c.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        assert r == (False, False)
        assert c.execute("SELECT owner_sub FROM pai.sessions").fetchall() == [("user-a",)]
        for q in ["SELECT title FROM pai.sessions", "SELECT * FROM pai.sessions", "SELECT content FROM pai.messages",
                  "UPDATE pai.sessions SET owner_sub='x'", "INSERT INTO pai.sessions (id, owner_sub) VALUES (gen_random_uuid(), 'x')",
                  "DELETE FROM pai.messages"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(q)


def test_purge_run_dry_and_apply(pg, store):
    from private_ai import purge
    import httpx
    a = store.create("user-a")
    store.append_exchange("user-a", a.id, "q", "a")
    store.create("user-deleted")
    store.append_exchange("user-deleted", store.list("user-deleted")[0].id, "q", "a")
    users = ["user-a"]

    def handler(req):
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "t"})
        if req.url.path.endswith("/users/count"):
            return httpx.Response(200, json=len(users))
        return httpx.Response(200, json=[{"id": u} for u in users])

    env = {"OIDC_ADMIN_BASE": "https://kc.invalid/admin/realms/private-ai", "OIDC_TOKEN_URL": "https://kc.invalid/token",
           "AI_PURGER_CLIENT_SECRET": "synthetic", "AI_SESSION_TTL_SECONDS": "86400"}
    with httpx.Client(transport=httpx.MockTransport(handler)) as http, psycopg.connect(pg["purger"], autocommit=True) as c:
        dry = purge.run(c, http, env)
        assert dry["mode"] == "dry-run" and dry["orphan_owners"] == 1 and "user-deleted" not in str(dry)
        assert len(store.list("user-deleted")) == 1  # dry-run은 삭제하지 않음
        res = purge.run(c, http, {**env, "AI_PURGE_APPLY": "true"})
        assert res["deleted_orphan_sessions"] == 1
    assert store.list("user-deleted") == []
    assert len(store.get("user-a", a.id).messages) == 2  # 존재 계정 데이터 유지
    with psycopg.connect(pg["su"], autocommit=True) as c:
        # messages도 CASCADE로 삭제됨(RLS가 참조 무결성 동작을 막지 않음)
        assert c.execute("SELECT count(*) FROM pai.messages WHERE owner_sub='user-deleted'").fetchone()[0] == 0
        c.execute("UPDATE pai.sessions SET updated_at = now() - interval '2 days'")
    with httpx.Client(transport=httpx.MockTransport(handler)) as http, psycopg.connect(pg["purger"], autocommit=True) as c:
        res = purge.run(c, http, {**env, "AI_PURGE_APPLY": "true"})
        assert res["deleted_expired_sessions"] == 1
    assert store.list("user-a") == []


def test_self_delete_postgres(pg, store, idp, mock_model, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "sessions", store)
    monkeypatch.setattr(main, "gate", main.Gate())
    monkeypatch.setattr(main, "jobs", main.JobStore())
    with TestClient(main.app) as client:
        a, b = idp("user-a"), idp("user-b")
        client.post("/api/v1/sessions", json={}, headers=a)
        client.post("/api/v1/sessions", json={}, headers=b)
        assert client.delete("/api/v1/me/data", headers=a).json() == {"deleted_sessions": 1}
        assert client.get("/api/v1/sessions", headers=a).json()["sessions"] == []
        assert len(client.get("/api/v1/sessions", headers=b).json()["sessions"]) == 1
