#!/usr/bin/env python3
"""Private AI CLI (stdlib only, offline 사용 가능).

로그인: OIDC Authorization Code + PKCE(S256), loopback redirect http://127.0.0.1:18765/callback.
비밀번호는 이 프로그램이 받지 않는다(브라우저의 Keycloak 화면에서만 입력).
토큰은 ~/.config/private-ai/token.json (0600)에 저장. 운영 Desktop은 OS credential store 사용(Phase 2).

설정 (한 번만): pai config --server https://llm.example.internal [--ca-file 내부CA.crt]
  → ~/.config/private-ai/config.json 에 저장. 환경 변수가 있으면 환경 변수가 우선.
  AI_API_URL       https://<orchestrator>        (HTTPS 필수)
  AI_OIDC_ISSUER   https://<keycloak>/realms/private-ai
  AI_CA_FILE       내부 CA 파일 경로(선택, 시스템 trust store에 없을 때)

사용
  pai                                      대화형 모드(스트리밍, 대화 맥락 유지, /help)
  pai -p "질문" [--search]                  한 번 묻고 종료(파이프 입력 가능: cat f.txt | pai -p "요약해줘")
  pai login [--no-browser] | logout | me | queue
  pai.py login [--no-browser]
  pai.py me | queue
  pai.py ask "질문"
  pai.py chat "질문" [--session ID]          (SSE 스트리밍, Ctrl+C로 취소 → 서버가 GPU 생성 중단)
  pai.py session new|list|show ID|delete ID|say ID "질문"
  pai.py job submit "질문" [--session ID] | job status ID | job cancel ID
  pai.py data delete --yes                 (본인 session/메시지 전체 삭제, 되돌릴 수 없음)
  pai.py logout
"""
import base64
import hashlib
import http.server
import json
import os
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

CLIENT_ID = os.getenv("AI_OIDC_CLIENT_ID", "private-ai-desktop")
REDIRECT = "http://127.0.0.1:18765/callback"
TOKEN_FILE = Path(os.getenv("AI_TOKEN_FILE", Path.home() / ".config/private-ai/token.json"))
CONFIG_FILE = Path(os.getenv("AI_CONFIG_FILE", Path.home() / ".config/private-ai/config.json"))
VERSION = "0.5.0-dev"
MAX_QUERY = 4000  # 서버 QueryIn.max_length와 동일
_CONFIG_KEYS = {"AI_API_URL": "api_url", "AI_OIDC_ISSUER": "oidc_issuer", "AI_CA_FILE": "ca_file"}


def config():
    try:
        return json.loads(CONFIG_FILE.read_text())
    except (OSError, ValueError):
        return {}


def setting(name):
    """환경 변수 > 설정 파일."""
    return os.getenv(name) or config().get(_CONFIG_KEYS.get(name, ""), "")


def configure(server, ca_file=None):
    """서버 주소 하나로 API/IdP 주소를 정한다(단일 도메인: / API, /auth Keycloak)."""
    server = server.rstrip("/")
    u = urllib.parse.urlsplit(server)
    if u.scheme != "https" or not u.hostname or u.username or u.query or (u.path not in ("", "/")):
        raise SystemExit("server must be https://host")
    data = {"api_url": server, "oidc_issuer": server + "/auth/realms/private-ai"}
    if ca_file:
        data["ca_file"] = str(Path(ca_file).expanduser().resolve())
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    CONFIG_FILE.write_text(json.dumps(data, indent=2))
    return data


def https_url(name):
    value = setting(name).rstrip("/")
    u = urllib.parse.urlsplit(value)
    if u.scheme != "https" or not u.hostname or u.username or u.query:
        raise SystemExit(f"{name} must be an https URL")
    return value


def ctx():
    c = ssl.create_default_context()
    if setting("AI_CA_FILE"):
        c.load_verify_locations(cafile=setting("AI_CA_FILE"))
    return c


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = None


def opener():
    global OPENER
    if OPENER is None:
        OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                             urllib.request.HTTPSHandler(context=ctx()))
    return OPENER


def http(method, url, data=None, headers=None, form=False, timeout=200):
    headers = dict(headers or {})
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener().open(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"detail": raw.decode(errors="replace")[:200]}


def endpoints():
    issuer = https_url("AI_OIDC_ISSUER")
    base = issuer + "/protocol/openid-connect"
    return {"auth": base + "/auth", "token": base + "/token", "logout": base + "/logout"}


def save(tok):
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {"access_token": tok["access_token"], "expires_at": time.time() + int(tok.get("expires_in", 300)) - 10,
            "refresh_token": tok.get("refresh_token"), "id_token": tok.get("id_token")}
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def load():
    if not TOKEN_FILE.exists():
        raise SystemExit("not logged in: run `pai login`")
    if os.name != "nt" and TOKEN_FILE.stat().st_mode & 0o077:  # Windows는 사용자 프로필 ACL에 의존
        raise SystemExit(f"{TOKEN_FILE} permissions too open (chmod 600)")
    return json.loads(TOKEN_FILE.read_text())


def access_token():
    if os.getenv("AI_ACCESS_TOKEN"):
        return os.environ["AI_ACCESS_TOKEN"]
    t = load()
    if time.time() < t["expires_at"]:
        return t["access_token"]
    if not t.get("refresh_token"):
        raise SystemExit("token expired: run `pai.py login`")
    status, tok = http("POST", endpoints()["token"], {"grant_type": "refresh_token", "client_id": CLIENT_ID,
                                                      "refresh_token": t["refresh_token"]}, form=True, timeout=15)
    if status != 200:
        TOKEN_FILE.unlink(missing_ok=True)
        raise SystemExit("session expired or revoked: run `pai.py login`")
    save(tok)
    return tok["access_token"]


def login(no_browser=False):
    ep = endpoints()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    url = ep["auth"] + "?" + urllib.parse.urlencode({
        "client_id": CLIENT_ID, "response_type": "code", "redirect_uri": REDIRECT, "scope": "openid",
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if urllib.parse.urlsplit(self.path).path == "/callback":
                result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("로그인 처리됨. 이 창을 닫으세요.".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 18765), Handler)
    srv.timeout = 300
    print("브라우저에서 로그인하세요:\n" + url, file=sys.stderr)
    if not no_browser:
        webbrowser.open(url)
    deadline = time.time() + 300
    while "state" not in result and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    if result.get("state") != state or "code" not in result:
        raise SystemExit("login failed (state mismatch, error or timeout)")
    status, tok = http("POST", ep["token"], {"grant_type": "authorization_code", "client_id": CLIENT_ID, "code": result["code"],
                                             "redirect_uri": REDIRECT, "code_verifier": verifier}, form=True, timeout=15)
    if status != 200:
        raise SystemExit(f"token exchange failed: {status}")
    idt = tok.get("id_token", "").split(".")
    if len(idt) == 3:
        claims = json.loads(base64.urlsafe_b64decode(idt[1] + "=" * (-len(idt[1]) % 4)))
        if claims.get("nonce") != nonce:
            raise SystemExit("nonce mismatch")
    save(tok)
    print("login ok", file=sys.stderr)


def logout():
    if TOKEN_FILE.exists():
        t = load()
        if t.get("refresh_token"):
            http("POST", endpoints()["logout"], {"client_id": CLIENT_ID, "refresh_token": t["refresh_token"]}, form=True, timeout=15)
        TOKEN_FILE.unlink()
    print("logged out", file=sys.stderr)


def api(method, path, data=None):
    status, body = http(method, https_url("AI_API_URL") + path, data, {"Authorization": "Bearer " + access_token()})
    if status >= 400:
        print(json.dumps({"status": status, **(body or {})}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
    return body


class ApiError(SystemExit):
    pass


KINDS = {"ip": "IP", "account": "계정", "name": "이름", "phone": "전화번호", "deny": "금지어"}


def stream(query, session_id=None, quiet=False, search=False):
    """SSE 수신: queued/search/start/token/done/error 이벤트를 처리해 토큰을 즉시 출력."""
    body = {"query": query}
    if session_id:
        body["session_id"] = session_id
    if search:
        body["search"] = True
    sources = []
    req = urllib.request.Request(https_url("AI_API_URL") + "/api/v1/stream", method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "text/event-stream",
                                          "Authorization": "Bearer " + access_token()})
    try:
        resp = opener().open(req, timeout=200)
    except urllib.error.HTTPError as e:
        raise ApiError(f"error {e.code}: {e.read()[:200].decode(errors='replace')}")
    event = None
    with resp:
        for raw in resp:
            line = raw.decode("utf-8").rstrip("\n")
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
                if event == "queued" and data.get("position"):
                    print(f"[대기 순번 {data['position']}]", file=sys.stderr)
                elif event == "search":
                    sources = data.get("sources", [])
                    red = ", ".join(f"{KINDS.get(k, k)} {n}" for k, n in data.get("redacted", {}).items())
                    msg = {"unavailable": "웹 검색 실패(검색 없이 답변)", "skipped": "민감 정보만 있어 검색 생략"}.get(
                        data.get("status"), f"웹 검색 결과 {data.get('results', 0)}건")
                    print(f"[{msg}{' · 검색어에서 제외: ' + red if red else ''}]", file=sys.stderr)
                elif event == "token":
                    print(data["text"], end="", flush=True)
                elif event == "done":
                    print()
                    if data.get("done_reason") == "length":
                        print("[답변이 길이 제한에 도달해 중간에 끝났습니다. '계속'이라고 입력하면 이어서 답합니다]", file=sys.stderr)
                    if sources:
                        print("출처 (외부 웹, 검증 필요):")
                        for i, src in enumerate(sources, 1):
                            print(f"  [{i}] {src.get('title', '')} - {src.get('url', '')}")
                    if not quiet:
                        print(f"[완료 queue={data.get('queue_ms')}ms infer={data.get('infer_ms')}ms]", file=sys.stderr)
                elif event == "error":
                    raise ApiError(f"\nerror {data.get('status')}: {data.get('detail')}")


def out(x):
    print(json.dumps(x, ensure_ascii=False, indent=2))


REPL_HELP = """명령
  /new              새 대화 시작
  /sessions         내 대화 목록
  /resume ID        이전 대화 이어서
  /delete [ID]      대화 삭제(없으면 현재 대화)
  /search on|off    웹 검색(허용된 역할만, 민감 정보 제거 후 검색)
  /queue  /me       대기열, 계정 정보
  /logout  /exit    로그아웃, 종료 (Ctrl+D)
입력: 줄 끝에 \\ 를 붙이면 다음 줄로 이어 쓰기. 답변 중 Ctrl+C = 생성 취소."""


def read_input(prompt="› "):
    lines = []
    while True:
        line = input(prompt if not lines else "  ")
        if line.endswith("\\"):
            lines.append(line[:-1])
            continue
        lines.append(line)
        return "\n".join(lines).strip()


def repl():
    try:
        import readline  # noqa: F401  (입력 기록/편집, Windows에는 없을 수 있음)
    except ImportError:
        pass
    try:
        access_token()
    except SystemExit:
        login()
    me_info = api("GET", "/api/v1/me")
    can_search = bool(api("GET", "/api/v1/plugins").get("external_search"))
    print(f"Private AI {VERSION} · {https_url('AI_API_URL')} · 역할 {', '.join(me_info['roles']) or '-'}"
          + (" · 웹 검색 가능(/search on)" if can_search else ""))
    print("질문을 입력하세요. /help 도움말, /exit 종료\n")
    sid, search = None, False
    while True:
        try:
            text = read_input()
        except EOFError:
            print()
            return
        except KeyboardInterrupt:
            print()
            continue
        if not text:
            continue
        if text.startswith("/"):
            cmd, _, arg = text.partition(" ")
            arg = arg.strip()
            try:
                if cmd in ("/exit", "/quit"):
                    return
                elif cmd == "/help":
                    print(REPL_HELP)
                elif cmd == "/new":
                    sid = None
                    print("[새 대화]")
                elif cmd == "/sessions":
                    for s in api("GET", "/api/v1/sessions")["sessions"]:
                        mark = "*" if s["id"] == sid else " "
                        print(f"{mark} {s['id']}  {s.get('title') or '(제목 없음)'}  메시지 {s.get('message_count', 0)}")
                elif cmd == "/resume" and arg:
                    d = api("GET", f"/api/v1/sessions/{arg}")
                    sid = d["id"]
                    for m in d.get("messages", [])[-4:]:
                        print(("나: " if m["role"] == "user" else "AI: ") + m["content"][:300])
                    print(f"[대화 {sid} 이어서]")
                elif cmd == "/delete":
                    target = arg or sid
                    if not target:
                        print("삭제할 대화가 없습니다.")
                    else:
                        api("DELETE", f"/api/v1/sessions/{target}")
                        sid = None if target == sid else sid
                        print("[삭제됨]")
                elif cmd == "/search":
                    if arg not in ("on", "off"):
                        print(f"웹 검색: {'켜짐' if search else '꺼짐'}  (/search on|off)")
                    elif arg == "on" and not can_search:
                        print("웹 검색 권한이 없습니다(ai-engineers 그룹 필요).")
                    else:
                        search = arg == "on"
                        print(f"[웹 검색 {'켜짐' if search else '꺼짐'}]")
                elif cmd == "/queue":
                    out(api("GET", "/api/v1/queue"))
                elif cmd == "/me":
                    out(api("GET", "/api/v1/me"))
                elif cmd == "/logout":
                    logout()
                    return
                else:
                    print("알 수 없는 명령입니다. /help")
            except SystemExit as e:  # API 오류는 표시하고 계속
                print(e, file=sys.stderr)
            continue
        if len(text) > MAX_QUERY:
            print(f"입력이 너무 깁니다({len(text)}자). 서버 한도 {MAX_QUERY}자", file=sys.stderr)
            continue
        try:
            if sid is None:
                sid = api("POST", "/api/v1/sessions", {"title": text[:40]})["id"]
            stream(text, sid, quiet=True, search=search)
        except KeyboardInterrupt:
            print("\n[취소됨]", file=sys.stderr)
        except SystemExit as e:
            print(e, file=sys.stderr)
        print()


def entry():
    """설치된 `pai` 명령 진입점."""
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        raise SystemExit(130)


def main(argv):
    if not argv:
        if sys.stdin.isatty() and sys.stdout.isatty():
            return repl()
        raise SystemExit(__doc__)
    cmd, rest = argv[0], argv[1:]
    if cmd in ("-h", "--help", "help"):
        return print(__doc__)
    if cmd in ("-v", "--version"):
        return print(VERSION)
    if cmd == "config":
        if "--server" in rest:
            ca = rest[rest.index("--ca-file") + 1] if "--ca-file" in rest else None
            return out(configure(rest[rest.index("--server") + 1], ca))
        return out(config())
    if cmd == "-p":
        use_search = "--search" in rest
        rest = [a for a in rest if a != "--search"]
        query = " ".join(rest)
        if not sys.stdin.isatty():
            piped = sys.stdin.read(MAX_QUERY + 1)
            query = f"{query}\n\n{piped}" if query else piped
        if not query.strip():
            raise SystemExit("usage: pai -p \"질문\"")
        if len(query) > MAX_QUERY:
            raise SystemExit(f"입력이 너무 깁니다({len(query)}자). 서버 한도 {MAX_QUERY}자")
        try:
            return stream(query, quiet=True, search=use_search)
        except KeyboardInterrupt:
            raise SystemExit("\n[취소됨]")
    if cmd == "login":
        return login("--no-browser" in rest)
    if cmd == "logout":
        return logout()
    if cmd == "me":
        return out(api("GET", "/api/v1/me"))
    if cmd == "queue":
        return out(api("GET", "/api/v1/queue"))
    if cmd == "ask" and rest:
        return print(api("POST", "/api/v1/query", {"mode": "chat", "query": " ".join(rest)})["answer"])
    if cmd == "chat" and rest:
        sid = None
        if "--session" in rest:
            i = rest.index("--session")
            sid = rest[i + 1]
            rest = rest[:i] + rest[i + 2:]
        try:
            return stream(" ".join(rest), sid)
        except KeyboardInterrupt:
            raise SystemExit("\n[취소됨]")
    if cmd == "data" and rest[:1] == ["delete"]:
        if "--yes" not in rest:
            raise SystemExit("본인 데이터가 모두 삭제됩니다. 확인하려면 --yes 를 붙이세요.")
        return out(api("DELETE", "/api/v1/me/data"))
    if cmd == "version":
        return out(api("POST", "/api/v1/query", {"mode": "version", "query": "releases"}))
    if cmd == "session" and rest:
        sub = rest[0]
        if sub == "new":
            return out(api("POST", "/api/v1/sessions", {}))
        if sub == "list":
            return out(api("GET", "/api/v1/sessions"))
        if sub == "show" and len(rest) == 2:
            return out(api("GET", f"/api/v1/sessions/{rest[1]}"))
        if sub == "delete" and len(rest) == 2:
            api("DELETE", f"/api/v1/sessions/{rest[1]}")
            return print("deleted")
        if sub == "say" and len(rest) >= 3:
            return print(api("POST", f"/api/v1/sessions/{rest[1]}/messages", {"query": " ".join(rest[2:])})["answer"])
    if cmd == "job" and rest:
        sub = rest[0]
        if sub == "submit" and len(rest) >= 2:
            body = {"query": rest[1]}
            if "--session" in rest:
                body["session_id"] = rest[rest.index("--session") + 1]
            return out(api("POST", "/api/v1/jobs", body))
        if sub == "status" and len(rest) == 2:
            return out(api("GET", f"/api/v1/jobs/{rest[1]}"))
        if sub == "cancel" and len(rest) == 2:
            return out(api("DELETE", f"/api/v1/jobs/{rest[1]}"))
    raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
