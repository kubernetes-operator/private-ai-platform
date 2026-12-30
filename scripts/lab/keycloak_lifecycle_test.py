#!/usr/bin/env python3
"""LAB ONLY: Keycloak 계정 수명주기 + API 권한/격리 E2E 검증.

운영자가 직접 실행한다. 합성 사용자(labtest-a/b/c)를 만들고 검증 후 삭제한다.
- 테스트 사용자 비밀번호는 실행 중 임의 생성되어 메모리에만 있고 출력/저장하지 않는다.
- Keycloak 관리자 자격은 Kubernetes Secret에서 프로세스 메모리로만 읽는다(출력 안 함).
- 실제 고객/운영 계정은 다루지 않는다. 사용자명 접두사 labtest- 외 계정은 건드리지 않는다.

사용:
  export KC_URL=https://<lab-host>:30843 AI_API_URL=https://<lab-host>:30844 AI_CA_FILE=/path/lab-ca.crt
  도메인: KC_URL=https://<도메인>/auth KC_ADMIN_URL=https://<lab-host>:30843 AI_API_URL=https://<도메인>
  .venv/bin/python scripts/lab/keycloak_lifecycle_test.py [--keep] [--restart-check]
  --restart-check: orchestrator를 rollout restart 하여 PostgreSQL 영속성 확인(lab ns 변경 1회)
"""
import base64
import hashlib
import html
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.parse

import httpx

REALM, CLIENT, REDIRECT = "private-ai", "private-ai-desktop", "http://127.0.0.1:18765/callback"
NS = os.getenv("LAB_NAMESPACE", "private-ai-lab")
PREFIX = "labtest-"
KC = os.environ["KC_URL"].rstrip("/")  # 사용자 로그인 주소(도메인 사용 시 https://<도메인>/auth)
KC_ADMIN = os.getenv("KC_ADMIN_URL", KC).rstrip("/")  # 관리 API(내부 NodePort). 도메인은 /auth/admin을 막음
API = os.environ["AI_API_URL"].rstrip("/")
def _verify():
    """시스템 CA(공인 인증서 도메인) + lab 내부 CA(NodePort) 둘 다 신뢰."""
    import ssl
    ctx = ssl.create_default_context()
    if os.getenv("AI_CA_FILE"):
        ctx.load_verify_locations(cafile=os.environ["AI_CA_FILE"])
    return ctx


VERIFY = _verify()
CACHE_WAIT = int(os.getenv("AI_REVOCATION_CACHE_SECONDS", "30")) + 3
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  ({info})" if info else ""), flush=True)


def secret_value(key):
    out = subprocess.run(["kubectl", "-n", NS, "get", "secret", "keycloak-bootstrap-admin", "-o", f"jsonpath={{.data.{key}}}"],
                         check=True, capture_output=True, text=True).stdout
    return base64.b64decode(out).decode()


def client():
    return httpx.Client(verify=VERIFY, trust_env=False, timeout=30, follow_redirects=False)


class Admin:
    def __init__(self):
        self.base = f"{KC_ADMIN}/admin/realms/{REALM}"
        self.authenticate()

    def authenticate(self):
        # master admin-cli access token 수명은 기본 60초 → 401 시 재발급(자격은 Secret에서 매번 메모리로만 읽음)
        with client() as c:
            r = c.post(f"{KC_ADMIN}/realms/master/protocol/openid-connect/token",
                       data={"grant_type": "password", "client_id": "admin-cli",
                             "username": secret_value("username"), "password": secret_value("password")})
        r.raise_for_status()
        self.h = {"Authorization": "Bearer " + r.json()["access_token"]}

    def req(self, method, path, **kw):
        with client() as c:
            r = c.request(method, self.base + path, headers=self.h, **kw)
        if r.status_code == 401:
            self.authenticate()
            with client() as c:
                r = c.request(method, self.base + path, headers=self.h, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"admin {method} {path} -> {r.status_code}")
        return r.json() if r.content else None

    def user_id(self, username):
        users = self.req("GET", "/users", params={"username": username, "exact": "true"})
        return users[0]["id"] if users else None

    def group_id(self, name):
        return next(g["id"] for g in self.req("GET", "/groups", params={"search": name}) if g["name"] == name)

    def create(self, username, groups):
        assert username.startswith(PREFIX)
        pw = secrets.token_urlsafe(18)
        self.req("POST", "/users", json={"username": username, "enabled": True, "emailVerified": True,
                                         "firstName": "Lab", "lastName": "Test", "email": f"{username}@example.invalid",
                                         "credentials": [{"type": "password", "value": pw, "temporary": True}]})
        uid = self.user_id(username)
        for g in groups:
            self.req("PUT", f"/users/{uid}/groups/{self.group_id(g)}")
        return uid, pw

    def cleanup(self):
        for u in self.req("GET", "/users", params={"search": PREFIX, "max": "100"}):
            if u["username"].startswith(PREFIX):
                self.req("DELETE", f"/users/{u['id']}")


def form_action(page, form_id):
    m = re.search(r'<form[^>]*id="' + form_id + r'"[^>]*action="([^"]+)"', page) or \
        re.search(r'<form[^>]*action="([^"]+)"[^>]*id="' + form_id + '"', page)
    return html.unescape(m.group(1)) if m else None


def page_hint(r):
    """실패 진단용: 상태코드, 페이지 제목, form id, 오류 문구만(입력값/비밀값 없음)."""
    title = re.search(r"<title>([^<]{0,80})", r.text or "")
    forms = re.findall(r'<form[^>]*id="([^"]+)"', r.text or "")
    err = re.search(r'(?:kc-feedback-text|input-error[^"]*)"[^>]*>\s*([^<]{0,120})', r.text or "")
    return f"status={r.status_code} title={title.group(1).strip() if title else '-'} forms={forms} msg={err.group(1).strip() if err else '-'}"


def follow(c, r):
    """Keycloak 내부 리다이렉트(required action 등)만 따라간다. 앱 redirect_uri에서 멈춘다."""
    for _ in range(5):
        loc = r.headers.get("location", "")
        if r.status_code not in (302, 303) or loc.startswith(REDIRECT):
            return r
        if not loc.startswith(KC):
            loc = urllib.parse.urljoin(KC, loc)
            if not loc.startswith(KC):
                return r
        r = c.get(loc)
    return r


LAST_LOGIN_ERROR = ""


def login(username, password, new_password=None):
    """브라우저 동작을 재현한 Authorization Code + PKCE 로그인(테스트 전용). 실패 시 None.
    new_password가 None이면 비밀번호 변경 화면에 도달하는 것까지만 확인하고 'UPDATE_PASSWORD'를 반환."""
    global LAST_LOGIN_ERROR
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    with client() as c:
        r = follow(c, c.get(f"{KC}/realms/{REALM}/protocol/openid-connect/auth", params={
            "client_id": CLIENT, "response_type": "code", "redirect_uri": REDIRECT, "scope": "openid",
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}))
        action = form_action(r.text, "kc-form-login")
        if not action:
            LAST_LOGIN_ERROR = "login form: " + page_hint(r)
            return None
        r = follow(c, c.post(action, data={"username": username, "password": password, "credentialId": ""}))
        update = form_action(r.text, "kc-passwd-update-form") if r.status_code == 200 else None
        if update:
            if not new_password:
                return "UPDATE_PASSWORD"
            r = follow(c, c.post(update, data={"password-new": new_password, "password-confirm": new_password}))
        loc = r.headers.get("location", "")
        if r.status_code not in (302, 303) or not loc.startswith(REDIRECT):
            LAST_LOGIN_ERROR = ("after password update: " if update else "after login: ") + page_hint(r)
            return None
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)
        if q.get("state", [None])[0] != state:
            return None
        t = c.post(f"{KC}/realms/{REALM}/protocol/openid-connect/token", data={
            "grant_type": "authorization_code", "client_id": CLIENT, "code": q["code"][0],
            "redirect_uri": REDIRECT, "code_verifier": verifier})
        return t.json() if t.status_code == 200 else None


def claims(token):
    p = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


def refresh(tok):
    with client() as c:
        r = c.post(f"{KC}/realms/{REALM}/protocol/openid-connect/token",
                   data={"grant_type": "refresh_token", "client_id": CLIENT, "refresh_token": tok["refresh_token"]})
    return r.json() if r.status_code == 200 else None


def api(tok, method, path, body=None):
    with client() as c:
        r = c.request(method, API + path, json=body, headers={"Authorization": "Bearer " + tok["access_token"]}, timeout=200)
    return r.status_code, (r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else None)


def stream_events(tok, body, stop_after_tokens=None):
    """SSE 호출. stop_after_tokens가 있으면 그만큼 받은 뒤 연결을 끊는다(취소 시나리오)."""
    evs = []
    with client() as c:
        with c.stream("POST", API + "/api/v1/stream", json=body, timeout=200,
                      headers={"Authorization": "Bearer " + tok["access_token"], "Accept": "text/event-stream"}) as r:
            if r.status_code != 200:
                return r.status_code, evs
            event = None
            for line in r.iter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    evs.append((event, json.loads(line[6:])))
                    if stop_after_tokens and sum(1 for e, _ in evs if e == "token") >= stop_after_tokens:
                        break
    return 200, evs


def restart_orchestrator():
    subprocess.run(["kubectl", "-n", NS, "rollout", "restart", "deploy/ai-orchestrator"], check=True, capture_output=True)
    subprocess.run(["kubectl", "-n", NS, "rollout", "status", "deploy/ai-orchestrator", "--timeout=180s"], check=True, capture_output=True)
    for _ in range(60):
        try:
            with client() as c:
                if c.get(API + "/readyz").status_code == 200:
                    return True
        except httpx.HTTPError:
            pass
        time.sleep(2)
    return False


def direct_grant_blocked():
    with client() as c:
        r = c.post(f"{KC}/realms/{REALM}/protocol/openid-connect/token",
                   data={"grant_type": "password", "client_id": CLIENT, "username": "labtest-none", "password": "x"})
    return r.status_code in (400, 401) and "unauthorized_client" in r.text


def main():
    keep = "--keep" in sys.argv
    adm = Admin()
    adm.cleanup()
    try:
        check("direct access grant(password) 차단", direct_grant_blocked())
        a_id, a_tmp = adm.create("labtest-a", ["ai-users"])
        b_id, b_tmp = adm.create("labtest-b", ["ai-users"])
        c_id, c_tmp = adm.create("labtest-c", [])  # 그룹/역할 없음
        a_pw, b_pw, c_pw = (secrets.token_urlsafe(18) for _ in range(3))

        first = login("labtest-a", a_tmp)
        check("임시 비밀번호 로그인 시 비밀번호 변경 화면 강제", first == "UPDATE_PASSWORD", LAST_LOGIN_ERROR if first is None else "")
        a = login("labtest-a", a_tmp, a_pw)
        err_a = LAST_LOGIN_ERROR if a is None else ""
        b = login("labtest-b", b_tmp, b_pw)
        c = login("labtest-c", c_tmp, c_pw)
        check("A/B/C 로그인(PKCE) 및 비밀번호 변경", a and b and c, err_a or LAST_LOGIN_ERROR if not (a and b and c) else "")
        if not (a and b and c):
            raise SystemExit("login failed; 이후 단계 중단")
        ca = claims(a["access_token"])
        check("token 클레임 sub/aud/azp/typ", ca.get("sub") == a_id and "private-ai-api" in (ca["aud"] if isinstance(ca["aud"], list) else [ca["aud"]])
              and ca.get("azp") == CLIENT and ca.get("typ") == "Bearer", f"iss={ca.get('iss')}")
        check("access token 수명 300초", ca["exp"] - ca["iat"] == 300, str(ca["exp"] - ca["iat"]))

        s, me = api(a, "GET", "/api/v1/me")
        check("A /me = user 역할", s == 200 and me["roles"] == ["user"] and me["sub"] == a_id, str(s))
        check("역할 없는 계정 403", api(c, "GET", "/api/v1/me")[0] == 403)
        check("user 역할 version 조회 403", api(a, "POST", "/api/v1/query", {"mode": "version", "query": "x"})[0] == 403)

        s, sess = api(a, "POST", "/api/v1/sessions", {"title": "lab synthetic"})
        sid = sess["id"]
        s, ans = api(a, "POST", f"/api/v1/sessions/{sid}/messages", {"query": "합성 테스트: 2+3은? 숫자만."})
        check("A session 대화(실제 Ollama)", s == 200 and ans["answer"].strip(), f"status={s}")
        check("B가 A session 조회 불가(404)", api(b, "GET", f"/api/v1/sessions/{sid}")[0] == 404)
        check("B가 A session 메시지 추가 불가(404)", api(b, "POST", f"/api/v1/sessions/{sid}/messages", {"query": "x"})[0] == 404)
        check("B session 목록에 A 데이터 없음", api(b, "GET", "/api/v1/sessions")[1]["sessions"] == [])

        # SSE 스트리밍 (실제 Ollama)
        st, evs = stream_events(a, {"query": "합성 테스트: 1부터 5까지 쉼표로 나열.", "session_id": sid})
        kinds = [e for e, _ in evs]
        check("SSE 스트리밍 queued→start→token→done", st == 200 and kinds[:2] == ["queued", "start"] and "token" in kinds and kinds[-1] == "done",
              f"events={len(evs)}")
        check("SSE 결과가 session에 저장", api(a, "GET", f"/api/v1/sessions/{sid}")[1]["message_count"] == 4)
        check("B는 A session으로 스트리밍 불가(404)", stream_events(b, {"query": "x", "session_id": sid})[0] == 404)
        st, evs = stream_events(a, {"query": "합성 테스트: 쿠버네티스 역사를 아주 길게 설명하라."}, stop_after_tokens=5)
        time.sleep(2)
        s2, q = api(a, "GET", "/api/v1/queue")
        check("스트림 중단 후 GPU 슬롯 해제", s2 == 200 and q["running"] is False and q["my_position"] is None, str(q))

        # 영속성(PostgreSQL): orchestrator 재시작 후에도 session 유지
        if "--restart-check" in sys.argv:
            check("orchestrator 재시작 후 Ready", restart_orchestrator())
            st, body = api(a, "GET", f"/api/v1/sessions/{sid}")
            check("재시작 후 session/메시지 유지(PostgreSQL)", st == 200 and body["message_count"] == 4, f"status={st}")
            check("재시작 후에도 B 접근 불가", api(b, "GET", f"/api/v1/sessions/{sid}")[0] == 404)

        # 셀프 삭제: B 데이터를 만든 뒤 B가 본인 데이터 삭제 → A 데이터는 유지
        _, sb = api(b, "POST", "/api/v1/sessions", {"title": "b synthetic"})
        st, body = api(b, "DELETE", "/api/v1/me/data")
        check("B 셀프 삭제(본인 session만)", st == 200 and body["deleted_sessions"] == 1, str(body))
        check("B 셀프 삭제 후 B 목록 비어 있음", api(b, "GET", "/api/v1/sessions")[1]["sessions"] == [])
        check("B 셀프 삭제 후 A 데이터 유지", api(a, "GET", f"/api/v1/sessions/{sid}")[0] == 200)

        # 역할 변경: 그룹 추가 → 새 토큰에 engineer 반영
        eng = adm.group_id("ai-engineers")
        adm.req("PUT", f"/users/{a_id}/groups/{eng}")
        a = refresh(a)
        s, me = api(a, "GET", "/api/v1/me")
        check("역할 추가 후 engineer 반영", "engineer" in me["roles"], str(me["roles"]))
        check("engineer version 조회 허용(403 아님)", api(a, "POST", "/api/v1/query", {"mode": "version", "query": "x"})[0] in (200, 503))
        adm.req("DELETE", f"/users/{a_id}/groups/{eng}")
        a = refresh(a)
        check("역할 제거 후 version 403", api(a, "POST", "/api/v1/query", {"mode": "version", "query": "x"})[0] == 403)

        # 비활성화: 기존(만료 전) 토큰도 revocation 확인으로 차단
        u = adm.req("GET", f"/users/{b_id}")
        u["enabled"] = False
        adm.req("PUT", f"/users/{b_id}", json=u)
        check("비활성 사용자 신규 로그인 불가", login("labtest-b", b_pw) is None)
        check("비활성 사용자 refresh 불가", refresh(b) is None)
        time.sleep(CACHE_WAIT)
        check(f"비활성 사용자 기존 토큰 API 차단(≤{CACHE_WAIT}s)", api(b, "GET", "/api/v1/me")[0] == 401)
        u["enabled"] = True
        adm.req("PUT", f"/users/{b_id}", json=u)
        b = login("labtest-b", b_pw)
        check("재활성화 후 로그인 가능", b and api(b, "GET", "/api/v1/me")[0] == 200)

        # 관리자 강제 로그아웃
        adm.req("POST", f"/users/{a_id}/logout")
        time.sleep(CACHE_WAIT)
        check("강제 로그아웃 후 기존 토큰 차단", api(a, "GET", "/api/v1/me")[0] == 401)

        # 계정 삭제
        adm.req("DELETE", f"/users/{c_id}")
        check("삭제 계정 로그인 불가", login("labtest-c", c_pw) is None)
    finally:
        if not keep:
            adm.cleanup()
    failed = [n for n, ok in results if not ok]
    print(f"\nSUMMARY: {len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
