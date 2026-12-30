import asyncio
import hashlib
import json
import logging
import os
import ssl
import time
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from . import search as websearch
from . import snapshot as snapshot_schema
from .audit import audit
from .sessions import LimitExceeded, NotFound, SessionStore

log = logging.getLogger("private_ai")
app = FastAPI(title="Private AI Platform", docs_url=None, redoc_url=None, openapi_url=None)
bearer = HTTPBearer(auto_error=False)
roles_allowed = {"user", "engineer", "security-admin", "system-admin"}
version_roles = {"engineer", "security-admin", "system-admin"}


def env(name, default=None):
    return os.getenv(name, default)


def env_int(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        raise HTTPException(503, "Service configuration unavailable") from None


def endpoint(name, https_only=False):
    value = env(name, "")
    url = urlsplit(value)
    if url.scheme not in ({"https"} if https_only else {"http", "https"}) or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise HTTPException(503, "Service configuration unavailable")
    return value.rstrip("/")


def ssl_context():
    """OIDC 연결용 TLS context. OIDC_CA_FILE(내부 CA)만 추가 신뢰하며 검증 비활성화 옵션은 없다."""
    ctx = ssl.create_default_context()
    ca = env("OIDC_CA_FILE")
    if ca:
        ctx.load_verify_locations(cafile=ca)
    return ctx


# ---------------------------------------------------------------- shared HTTP clients
# 요청마다 httpx client를 새로 만들면 TLS/연결 풀 객체가 누적돼 메모리가 계속 증가한다
# (실측: 4,000회 527MiB vs 공유 48MiB → lab에서 512Mi 한도 초과로 약 3시간마다 재시작).
# 프로세스당 하나를 재사용한다. 이벤트 루프/팩토리가 바뀌면(테스트) 새로 만든다.
_clients: dict = {}


def model_client() -> httpx.AsyncClient:
    key = ("model", httpx.AsyncClient, id(asyncio.get_running_loop()))
    c = _clients.get(key)
    if c is None or c.is_closed:
        for k in [k for k in _clients if k[0] == "model"]:
            _clients.pop(k)  # 이전 루프의 client는 해당 루프에서만 닫을 수 있어 참조만 해제
        c = _clients[key] = httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                              limits=httpx.Limits(max_connections=8, max_keepalive_connections=2))
    return c


def idp_client() -> httpx.Client:
    key = ("idp", httpx.Client, env("OIDC_CA_FILE"))
    c = _clients.get(key)
    if c is None or c.is_closed:
        for k in [k for k in _clients if k[0] == "idp"]:
            _clients.pop(k).close()
        c = _clients[key] = httpx.Client(timeout=5, verify=ssl_context(), trust_env=False, follow_redirects=False)
    return c


# ---------------------------------------------------------------- security middleware
class BodyLimit:
    """Gateway 제한과 별도로 앱에서도 요청 본문 크기를 제한한다(defense in depth)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = int(os.getenv("AI_MAX_BODY_BYTES", "65536"))
        for k, v in scope.get("headers", []):
            if k == b"content-length" and v.isdigit() and int(v) > limit:
                return await JSONResponse({"detail": "Request body too large"}, 413)(scope, receive, send)
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, "Request body too large")
            return message

        await self.app(scope, limited_receive, send)


API_PREFIXES = ("/api/", "/v1/", "/healthz", "/readyz")


def web_csp() -> bytes:
    """웹 화면 CSP: 외부 스크립트/CDN 금지, 인라인 스크립트 금지. IdP가 다른 origin이면 그 origin만 연결 허용."""
    connect = ["'self'"]
    issuer = env("OIDC_ISSUER")
    if issuer:
        u = urlsplit(issuer)
        connect.append(f"{u.scheme}://{u.netloc}")
    return ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
            f"connect-src {' '.join(dict.fromkeys(connect))}; manifest-src 'self'; worker-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'").encode()


class SecurityHeaders:
    """Request ID 부여 및 캐시/스니핑/외부 리소스 차단 헤더. 순수 ASGI(연결 끊김 감지 유지).
    API 경로는 모든 리소스 차단 CSP, 웹 화면 경로는 자기 origin만 허용하는 CSP."""
    HEADERS = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
               (b"referrer-policy", b"no-referrer")]
    API_CSP = (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid = str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = rid
        path = scope.get("path", "")
        csp = self.API_CSP if path.startswith(API_PREFIXES) else (b"content-security-policy", web_csp())

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + self.HEADERS + [csp, (b"x-request-id", rid.encode())]
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(BodyLimit)
app.add_middleware(SecurityHeaders)


# ---------------------------------------------------------------- authentication
class Principal(BaseModel):
    sub: str
    roles: set[str]


def decode_access_token(token, key, issuer, audience, client_id):
    claims = jwt.decode(token, key, algorithms=["RS256"], issuer=issuer,
                        audience=audience, options={"require": ["exp", "iat", "sub", "iss", "aud"]})
    allowed = {c.strip() for c in client_id.split(",") if c.strip()}  # 예: "private-ai-desktop,private-ai-web"
    if claims.get("typ") != "Bearer" or claims.get("azp") not in allowed:
        raise jwt.InvalidTokenError("Wrong token type or client")
    roles = set(claims.get("realm_access", {}).get("roles", [])) & roles_allowed
    if not claims["sub"] or not isinstance(claims["sub"], str):
        raise jwt.InvalidTokenError("Missing subject")
    return Principal(sub=claims["sub"], roles=roles)


# JWT verification uses a fixed, administrator-controlled JWKS URL, never a token URL.
# The internal CA must be trusted by the process. No TLS verification bypass.
_jwks = {}


class RevocationCache:
    """선택 기능: OIDC userinfo로 계정 비활성화/세션 로그아웃을 access token 만료 전에 반영.

    OIDC_USERINFO_URL이 설정되면 토큰(해시)별로 AI_REVOCATION_CACHE_SECONDS 동안 결과를 캐시한다.
    사용자 본인의 토큰만 사용하므로 Orchestrator에 IdP 관리자 권한/비밀이 필요 없다.
    IdP 장애 시 fail-closed(503).
    """

    def __init__(self):
        self.cache: dict[str, tuple[float, bool]] = {}

    def check(self, token: str, sub: str):
        url = env("OIDC_USERINFO_URL")
        if not url:
            return
        url = endpoint("OIDC_USERINFO_URL", True)
        ttl = env_int("AI_REVOCATION_CACHE_SECONDS", 30)
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        hit = self.cache.get(key)
        if hit and now - hit[0] < ttl:
            active = hit[1]
        else:
            try:
                res = idp_client().get(url, headers={"Authorization": "Bearer " + token})
            except httpx.HTTPError:
                raise HTTPException(503, "Identity service unavailable") from None
            if res.status_code in (401, 403):
                active = False
            elif res.status_code == 200:
                try:
                    active = res.json().get("sub") == sub
                except ValueError:
                    active = False
            else:
                raise HTTPException(503, "Identity service unavailable")
            if len(self.cache) > 10000:
                self.cache.clear()
            self.cache[key] = (now, active)
        if not active:
            raise HTTPException(401, "Session revoked")


revocation = RevocationCache()


def principal(auth: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if not auth or len(auth.credentials) > 16384:
        raise HTTPException(401, "Authentication required")
    issuer = endpoint("OIDC_ISSUER", True)
    jwks_url = endpoint("OIDC_JWKS_URL", True)
    try:
        client = _jwks.get(jwks_url)
        if client is None:
            client = jwt.PyJWKClient(jwks_url, timeout=5, lifespan=300, ssl_context=ssl_context())
            _jwks[jwks_url] = client
        key = client.get_signing_key_from_jwt(auth.credentials).key
        p = decode_access_token(auth.credentials, key, issuer,
                                env("OIDC_AUDIENCE", "private-ai-api"),
                                env("OIDC_CLIENT_ID", "private-ai-desktop"))
    except jwt.PyJWKClientConnectionError:
        raise HTTPException(503, "Identity service unavailable") from None
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError):
        raise HTTPException(401, "Invalid access token") from None
    if not p.roles:
        raise HTTPException(403, "Role required")
    revocation.check(auth.credentials, p.sub)
    return p


# ---------------------------------------------------------------- request models
class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["chat", "version"] = "chat"
    query: str = Field(min_length=1, max_length=4000)


class SessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=80)


class SessionMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=4000)


class StreamCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=4000)
    session_id: uuid.UUID | None = None
    search: bool = False  # 외부 웹 검색(Mode B): AI_SEARCH_URL 설정 + 허용 역할만


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=4000)
    session_id: uuid.UUID | None = None


# ---------------------------------------------------------------- single GPU gate
class Gate:
    """단일 GPU 공유 queue. Single event loop, one Uvicorn worker and one replica only.

    - 사용자당 동시 1건(대기+실행). 초과 시 429.
    - 전체 대기 AI_MAX_QUEUE 건 + 실행 1건. 초과 시 429.
    - 대기 시간 제한 AI_QUEUE_TIMEOUT_SECONDS 초과 시 503(Retry-After), 추론 시간 제한
      AI_TIMEOUT_SECONDS 초과 시 504. 취소/타임아웃 시 lock과 사용자 슬롯이 반드시 해제된다.
    - asyncio.Lock은 FIFO 순서로 대기자를 깨운다.
    """

    def __init__(self):
        self.lock = asyncio.Lock()
        self.active_users = set()
        self.waiting: list[str] = []
        self.running: str | None = None
        self.stats = {"completed": 0, "rejected": 0, "queue_timeout": 0, "timeout": 0, "cancelled": 0, "failed": 0}

    def position(self, sub):
        if self.running == sub:
            return 0
        return self.waiting.index(sub) + 1 if sub in self.waiting else None

    def reserve(self, sub):
        """사용자 슬롯 예약(동기). 응답 시작 전에 429를 결정하기 위해 분리했다."""
        if sub in self.active_users or len(self.active_users) >= 1 + env_int("AI_MAX_QUEUE", 8):
            self.stats["rejected"] += 1
            raise HTTPException(429, "Request capacity exceeded", headers={"Retry-After": "5"})
        self.active_users.add(sub)

    async def acquire(self, sub, metrics):
        """예약된 사용자가 GPU lock을 FIFO로 획득. 대기 시간 초과 시 503."""
        self.waiting.append(sub)
        t0 = time.monotonic()
        try:
            async with asyncio.timeout(env_int("AI_QUEUE_TIMEOUT_SECONDS", 120)):
                await self.lock.acquire()
        except TimeoutError:
            self.stats["queue_timeout"] += 1
            raise HTTPException(503, "Queue wait timeout", headers={"Retry-After": "10"}) from None
        except asyncio.CancelledError:
            self.stats["cancelled"] += 1
            raise
        finally:
            self.waiting.remove(sub)
        metrics["queue_ms"] = int((time.monotonic() - t0) * 1000)
        self.running = sub

    def release(self, sub, acquired):
        if acquired:
            self.running = None
            self.lock.release()
        self.active_users.discard(sub)

    async def execute(self, sub, fn, metrics=None):
        metrics = metrics if metrics is not None else {}
        self.reserve(sub)
        acquired = False
        try:
            await self.acquire(sub, metrics)
            acquired = True
            t1 = time.monotonic()
            try:
                async with asyncio.timeout(env_int("AI_TIMEOUT_SECONDS", 180)):
                    result = await fn()
                self.stats["completed"] += 1
                return result
            except TimeoutError:
                self.stats["timeout"] += 1
                raise HTTPException(504, "Request timeout") from None
            except asyncio.CancelledError:
                self.stats["cancelled"] += 1
                raise
            except HTTPException:
                self.stats["failed"] += 1
                raise
            finally:
                metrics["infer_ms"] = int((time.monotonic() - t1) * 1000)
        finally:
            self.release(sub, acquired)


gate = Gate()
def make_session_store():
    """AI_SESSION_BACKEND=memory(기본, 비영속) | postgres(RLS, PG* 환경 변수로 접속)."""
    limits = dict(max_sessions=int(env("AI_MAX_SESSIONS_PER_USER", "20")),
                  max_messages=int(env("AI_MAX_MESSAGES_PER_SESSION", "40")),
                  ttl_seconds=int(env("AI_SESSION_TTL_SECONDS", "86400")))
    backend = env("AI_SESSION_BACKEND", "memory")
    if backend == "postgres":
        from .sessions_pg import PgSessionStore
        return PgSessionStore(**limits)
    if backend != "memory":
        raise RuntimeError("Unknown AI_SESSION_BACKEND")
    return SessionStore(**limits)


sessions = make_session_store()


async def store_call(fn, *args):
    """세션 저장소 호출(Postgres는 blocking I/O) → 이벤트 루프를 막지 않도록 스레드에서 실행."""
    return await asyncio.to_thread(fn, *args)


# ---------------------------------------------------------------- model client
SYSTEM_PROMPT = "한국어로 답변하라. 확인 불가한 정보는 표시하라. 외부 도구는 사용할 수 없다."


async def infer(query, history=None):
    url = endpoint("OLLAMA_URL")
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *(history or []), {"role": "user", "content": query}]
    payload = {"model": env("OLLAMA_MODEL", "gemma4:e2b"), "stream": False, "messages": messages,
               "options": {"num_ctx": int(env("AI_CONTEXT", "4096")), "num_predict": int(env("AI_MAX_OUTPUT", "768")), "temperature": 0.1}}
    # gemma4는 system prompt가 있으면 thinking을 시작해 num_predict를 모두 소진하고 빈 답변을 반환한다(실측).
    # 기본은 think=false. thinking 내용은 응답에 포함하지 않는다.
    payload["think"] = env("AI_THINK", "false").lower() == "true"
    if env("AI_KEEP_ALIVE"):
        payload["keep_alive"] = env("AI_KEEP_ALIVE")
    try:
        # 요청이 취소되면 httpx 연결이 닫히고 Ollama는 해당 생성을 중단한다(실측: docs/TEST_RESULTS.md).
        res = await model_client().post(url + "/api/chat", json=payload, timeout=float(env("AI_TIMEOUT_SECONDS", "180")))
        res.raise_for_status()
        result = res.json()
        answer = result["message"]["content"]
        if not isinstance(answer, str):
            raise ValueError("Invalid model response")
        if not answer.strip():
            # 출력 한도 소진 등으로 빈 답변: 성공으로 위장하지 않는다.
            raise HTTPException(502, "Model returned no answer")
        return {"model": payload["model"], "answer": answer, "sources": [], "done_reason": result.get("done_reason")}
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        raise HTTPException(502, "Local model unavailable") from None


async def run_until_disconnect(request: Request, coro):
    """클라이언트 연결이 끊기면 대기/추론 작업을 취소해 GPU 시간을 회수한다."""
    task = asyncio.ensure_future(coro)
    interval = float(env("AI_DISCONNECT_POLL_SECONDS", "0.5"))
    while True:
        done, _ = await asyncio.wait({task}, timeout=interval)
        if done:
            return task.result()
        if await request.is_disconnected():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, HTTPException):
                pass
            raise HTTPException(499, "Client closed request")


async def infer_stream(query, history=None, context=None):
    """Ollama stream=true. token 문자열을 순서대로 반환. 취소 시 연결을 닫아 생성 중단.
    context: 검색 결과(비신뢰 데이터) — 별도 system 메시지로 전달하고 사용자 질문과 섞지 않는다."""
    url = endpoint("OLLAMA_URL")
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *(history or []),
                *([{"role": "system", "content": context}] if context else []), {"role": "user", "content": query}]
    payload = {"model": env("OLLAMA_MODEL", "gemma4:e2b"), "stream": True, "messages": messages,
               "think": env("AI_THINK", "false").lower() == "true",
               "options": {"num_ctx": int(env("AI_CONTEXT", "4096")), "num_predict": int(env("AI_MAX_OUTPUT", "768")), "temperature": 0.1}}
    if env("AI_KEEP_ALIVE"):
        payload["keep_alive"] = env("AI_KEEP_ALIVE")
    try:
        async with model_client().stream("POST", url + "/api/chat", json=payload,
                                         timeout=float(env("AI_TIMEOUT_SECONDS", "180"))) as res:
            res.raise_for_status()
            async for line in res.aiter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if "error" in chunk:
                    raise ValueError("model error")
                text = chunk.get("message", {}).get("content", "")
                if not isinstance(text, str):
                    raise ValueError("Invalid model response")
                if text:
                    yield {"type": "token", "text": text}
                if chunk.get("done"):
                    yield {"type": "done", "done_reason": chunk.get("done_reason")}
                    return
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise HTTPException(502, "Local model unavailable") from None


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class Lease:
    """요청 1건의 GPU 슬롯. release()는 멱등이라 generator finally와 응답 종료 양쪽에서 호출해도 안전."""

    def __init__(self, gate_, sub):
        self.gate, self.sub = gate_, sub
        self.acquired = False
        self.closed = False

    async def acquire(self, metrics):
        await self.gate.acquire(self.sub, metrics)
        self.acquired = True

    def release(self):
        if self.closed:
            return
        self.closed = True
        self.gate.release(self.sub, self.acquired)
        self.acquired = False


class GuardedStream(StreamingResponse):
    """응답이 어떤 이유로 끝나든(정상, 연결 종료, generator 미시작) lease를 해제한다."""

    def __init__(self, content, lease: Lease, **kw):
        super().__init__(content, **kw)
        self.lease = lease

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()
            finally:
                self.lease.release()


async def run_search(query_text):
    """민감어 제거 → SearXNG 검색. 반환: (검색 이벤트 데이터, 모델 context|None, 결과 목록)."""
    cleaned, redacted = websearch.redact(query_text)
    info = {"redacted": redacted, "results": 0, "status": "ok"}
    if len(cleaned) < 2:
        info["status"] = "skipped"  # 민감어 제거 후 검색할 내용이 없음
        return info, None, []
    try:
        results = await websearch.web_search(model_client(), endpoint("AI_SEARCH_URL"), cleaned[:300],
                                             limit=env_int("AI_SEARCH_RESULTS", 5))
    except websearch.SearchUnavailable:
        info["status"] = "unavailable"
        return info, None, []
    info["results"] = len(results)
    info["sources"] = [{"title": r["title"], "url": r["url"]} for r in results]
    return info, (websearch.build_context(results) if results else None), results


async def stream_chat(p: Principal, lease: Lease, query_text: str, session_id: str | None, rid: str | None,
                      search: bool = False):
    """SSE 이벤트: queued → (search) → start → token* → done | error."""
    metrics, answer, status, done_reason = {}, [], 200, None
    context, results = None, []
    try:
        yield sse("queued", {"request_id": rid, "position": len(gate.waiting) + (1 if gate.running else 0)})
        try:
            history = await store_call(sessions.history, p.sub, session_id, int(env("AI_HISTORY_CHARS", "6000"))) if session_id else None
            if search:  # GPU를 잡기 전에 검색(대기열 시간을 검색에 쓰지 않음)
                info, context, results = await run_search(query_text)
                metrics["search_results"] = info["results"]
                metrics["redacted"] = sum(info["redacted"].values())
                yield sse("search", info)
            # GPU 대기 중에도 주기적으로 대기 순번을 보낸다: 프록시/Gateway idle timeout(NGINX 기본 60초)으로
            # 대기 중 연결이 끊기는 것을 막고, 사용자에게 진행 상황을 보여준다.
            acq = asyncio.ensure_future(lease.acquire(metrics))
            try:
                while True:
                    done, _ = await asyncio.wait({acq}, timeout=float(env("AI_SSE_HEARTBEAT_SECONDS", "15")))
                    if done:
                        break
                    yield sse("queued", {"request_id": rid, "position": gate.position(p.sub) or 0})
            finally:
                if not acq.done():
                    acq.cancel()
                    try:
                        await acq
                    except (asyncio.CancelledError, HTTPException):
                        pass
            acq.result()
        except NotFound:
            status = 404
            yield sse("error", {"status": 404, "detail": "Session not found"})
            return
        except HTTPException as exc:
            status = exc.status_code
            yield sse("error", {"status": exc.status_code, "detail": exc.detail})
            return
        yield sse("start", {"queue_ms": metrics.get("queue_ms", 0)})
        t1 = time.monotonic()
        # 내부 generator를 명시적으로 닫아야 Ollama HTTP 연결이 즉시 종료된다(GC에 맡기면 생성이 계속됨).
        model_stream = infer_stream(query_text, history, **({"context": context} if context else {}))
        try:
            async with asyncio.timeout(env_int("AI_TIMEOUT_SECONDS", 180)):
                async for ev in model_stream:
                    if ev["type"] == "token":
                        answer.append(ev["text"])
                        yield sse("token", {"text": ev["text"]})
                    else:
                        done_reason = ev["done_reason"]
        except TimeoutError:
            status = 504
            gate.stats["timeout"] += 1
            yield sse("error", {"status": 504, "detail": "Request timeout"})
            return
        except HTTPException as exc:
            status = exc.status_code
            gate.stats["failed"] += 1
            yield sse("error", {"status": exc.status_code, "detail": exc.detail})
            return
        finally:
            metrics["infer_ms"] = int((time.monotonic() - t1) * 1000)
            await model_stream.aclose()
        text = "".join(answer)
        if not text.strip():
            status = 502
            yield sse("error", {"status": 502, "detail": "Model returned no answer"})
            return
        gate.stats["completed"] += 1
        lease.release()  # 저장 전에 GPU를 먼저 반납
        if session_id:
            try:
                await store_call(sessions.append_exchange, p.sub, session_id, query_text,
                                 text + websearch.sources_text(results))
            except (NotFound, LimitExceeded):
                status = 409
                yield sse("error", {"status": 409, "detail": "Session message limit reached"})
                return
        yield sse("done", {"done_reason": done_reason, "answer_chars": len(text), **metrics})
    except (asyncio.CancelledError, GeneratorExit):
        status = 499
        if lease.acquired:
            gate.stats["cancelled"] += 1
        raise
    finally:
        lease.release()
        audit("stream", p.sub, request_id=rid, route="stream", status=status, session_id=session_id,
              prompt_chars=len(query_text), answer_chars=len("".join(answer)), done_reason=done_reason, **metrics)


def version_snapshot():
    try:
        data = snapshot_schema.load(env("AI_SNAPSHOT", "data/releases.json"))
        return {"mode": "version", "snapshot": data, "warning": "공개 릴리스 목록이며 지원 버전/호환성/EOS 판정이 아님. 수집 시점 기준."}
    except (OSError, ValueError):
        raise HTTPException(503, "Approved snapshot unavailable") from None


def search_roles():
    return {r.strip() for r in env("AI_SEARCH_ROLES", "engineer").split(",") if r.strip()}


def search_allowed(p: Principal) -> bool:
    return bool(env("AI_SEARCH_URL")) and bool(p.roles & search_roles())


def require_airgap():
    if env("AI_MODE", "airgap") != "airgap":
        raise HTTPException(503, "Only airgap mode is implemented")


async def guarded_chat(request: Request, p: Principal, query_text: str, session_id: str | None = None, route="query"):
    """공통 chat 경로: queue → Ollama → (session 저장) → 감사 기록(메타데이터만)."""
    history = await store_call(sessions.history, p.sub, session_id, int(env("AI_HISTORY_CHARS", "6000"))) if session_id else None
    metrics = {}
    rid = getattr(request.state, "request_id", None)
    try:
        result = await run_until_disconnect(request, gate.execute(p.sub, lambda: infer(query_text, history) if history else infer(query_text), metrics))
    except HTTPException as exc:
        audit("chat", p.sub, request_id=rid, route=route, status=exc.status_code, session_id=session_id,
              prompt_chars=len(query_text), **metrics)
        raise
    if session_id:
        try:
            await store_call(sessions.append_exchange, p.sub, session_id, query_text, result["answer"])
        except NotFound:
            raise HTTPException(404, "Session not found") from None
        except LimitExceeded:
            raise HTTPException(409, "Session message limit reached") from None
    audit("chat", p.sub, request_id=rid, route=route, status=200, session_id=session_id, prompt_chars=len(query_text),
          answer_chars=len(result.get("answer", "")), done_reason=result.get("done_reason"), **metrics)
    return result


# ---------------------------------------------------------------- jobs (async + explicit cancel)
class Job:
    def __init__(self, owner, session_id):
        self.id = str(uuid.uuid4())
        self.owner = owner
        self.session_id = session_id
        self.status = "queued"
        self.created_at = time.time()
        self.finished_at = None
        self.result = None
        self.error = None
        self.task: asyncio.Task | None = None

    def view(self):
        out = {"id": self.id, "status": self.status, "created_at": int(self.created_at), "session_id": self.session_id,
               "position": gate.position(self.owner) if self.status in ("queued", "running") else None}
        if self.result is not None:
            out["result"] = self.result
        if self.error is not None:
            out["error"] = self.error
        return out


class JobStore:
    def __init__(self):
        self.jobs: dict[str, Job] = {}

    def gc(self):
        ttl = int(env("AI_JOB_TTL_SECONDS", "600"))
        now = time.time()
        for jid in [j.id for j in self.jobs.values() if j.finished_at and now - j.finished_at > ttl]:
            del self.jobs[jid]

    def get(self, owner, job_id) -> Job:
        self.gc()
        j = self.jobs.get(job_id)
        if j is None or j.owner != owner:
            raise HTTPException(404, "Job not found")
        return j


jobs = JobStore()


async def _run_job(job: Job, query_text: str):
    try:
        history = await store_call(sessions.history, job.owner, job.session_id, int(env("AI_HISTORY_CHARS", "6000"))) if job.session_id else None
    except NotFound:
        job.status, job.error, job.finished_at = "failed", "Session unavailable", time.time()
        return
    metrics = {}

    async def call():
        job.status = "running"
        return await (infer(query_text, history) if history else infer(query_text))

    try:
        job.result = await gate.execute(job.owner, call, metrics)
        if job.session_id:
            await store_call(sessions.append_exchange, job.owner, job.session_id, query_text, job.result["answer"])
        job.status = "succeeded"
        status = 200
    except asyncio.CancelledError:
        job.status, job.error, status = "cancelled", "Cancelled by user", 499
    except HTTPException as exc:
        job.status, job.error, status = "failed", exc.detail, exc.status_code
    except (NotFound, LimitExceeded):
        job.status, job.error, status = "failed", "Session unavailable", 409
    finally:
        job.finished_at = time.time()
    audit("job", job.owner, job_id=job.id, route="jobs", status=status, session_id=job.session_id,
          prompt_chars=len(query_text), **metrics)


# ---------------------------------------------------------------- routes
# ---------------------------------------------------------------- web UI (정적 파일, 외부 리소스 없음)
WEB_DIR = Path(__file__).resolve().parent / "web"


@app.get("/", include_in_schema=False)
def web_index():
    return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8")


@app.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest():
    return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def web_sw():
    return FileResponse(WEB_DIR / "sw.js", media_type="text/javascript; charset=utf-8")


@app.get("/web-config.json", include_in_schema=False)
def web_config():
    """브라우저 로그인 설정(공개 정보만): IdP issuer와 공개 client ID."""
    return {"issuer": endpoint("OIDC_ISSUER", True), "client_id": env("AI_WEB_CLIENT_ID", "private-ai-web")}


app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")


@app.get("/healthz")
def health():
    return {"status": "alive"}


_ready_cache = {"t": 0.0, "ok": False}


@app.get("/readyz")
async def ready():
    """Ollama 도달 및 고정 모델(선택적으로 digest) 존재 확인. 상세 원인은 응답하지 않는다."""
    now = time.monotonic()
    if now - _ready_cache["t"] > 10:
        ok = False
        try:
            res = await model_client().get(endpoint("OLLAMA_URL") + "/api/tags", timeout=3)
            res.raise_for_status()
            model, digest = env("OLLAMA_MODEL", "gemma4:e2b"), env("OLLAMA_MODEL_DIGEST")
            ok = any(m.get("name") == model and (not digest or m.get("digest") == digest)
                     for m in res.json().get("models", []))
            if ok and hasattr(sessions, "ping"):
                ok = await asyncio.to_thread(sessions.ping)
        except Exception:  # 의존성 실패 원인은 응답/로그에 노출하지 않는다
            ok = False
        _ready_cache.update(t=now, ok=ok)
    if not _ready_cache["ok"]:
        return JSONResponse({"status": "not_ready"}, 503)
    return {"status": "ready"}


@app.get("/api/v1/me")
def me(p: Principal = Depends(principal)):
    return {"sub": p.sub, "roles": sorted(p.roles)}


@app.delete("/api/v1/me/data")
async def delete_my_data(p: Principal = Depends(principal)):
    """본인 데이터 전체 삭제(session/메시지, 미완료 job 취소). 다른 사용자 데이터에는 영향 없음.
    진행 중인 동기/스트리밍 요청이 있으면 삭제 후 재저장될 수 있으므로 409."""
    for job in [j for j in jobs.jobs.values() if j.owner == p.sub]:
        if job.finished_at is None and job.task:
            job.task.cancel()
            try:
                await job.task
            except asyncio.CancelledError:
                pass
        jobs.jobs.pop(job.id, None)
    if p.sub in gate.active_users:
        raise HTTPException(409, "Request in progress")
    deleted = await store_call(sessions.delete_all, p.sub)
    audit("self_delete", p.sub, status=200, reason=f"sessions={deleted}")
    return {"deleted_sessions": deleted}


@app.get("/v1/models")
def models(p: Principal = Depends(principal)):
    return {"object": "list", "data": [{"id": env("OLLAMA_MODEL", "gemma4:e2b"), "object": "model"}]}


@app.get("/api/v1/plugins")
def plugins(p: Principal = Depends(principal)):
    allowed = search_allowed(p)
    return {"plugins": [{"id": "version", "enabled": bool(p.roles & version_roles), "network": "offline"},
                        {"id": "web-search", "enabled": allowed, "network": "external",
                         "redaction": ["ip", "account", "name", "phone", "deny-list"]}],
            "external_search": allowed}


@app.get("/api/v1/queue")
def queue_status(p: Principal = Depends(principal)):
    # 다른 사용자의 식별자는 노출하지 않고 집계 수치와 본인 순번만 반환한다.
    return {"running": gate.running is not None, "waiting": len(gate.waiting),
            "capacity": 1 + env_int("AI_MAX_QUEUE", 8), "my_position": gate.position(p.sub)}


@app.post("/api/v1/query")
async def query(body: Query, request: Request, p: Principal = Depends(principal)):
    require_airgap()
    if body.mode == "version":
        if not p.roles & version_roles:
            raise HTTPException(403, "Engineer role required")
        return version_snapshot()
    return await guarded_chat(request, p, body.query)


# Sessions: owner = 검증된 token subject. 타인 소유는 404.
@app.post("/api/v1/sessions", status_code=201)
def create_session(body: SessionCreate, p: Principal = Depends(principal)):
    try:
        return sessions.create(p.sub, body.title).summary()
    except LimitExceeded:
        raise HTTPException(409, "Session limit reached") from None


@app.get("/api/v1/sessions")
def list_sessions(p: Principal = Depends(principal)):
    return {"sessions": [s.summary() for s in sessions.list(p.sub)]}


def _session(p, session_id: uuid.UUID):
    try:
        return sessions.get(p.sub, str(session_id))
    except NotFound:
        raise HTTPException(404, "Session not found") from None


@app.get("/api/v1/sessions/{session_id}")
def get_session(session_id: uuid.UUID, p: Principal = Depends(principal)):
    return _session(p, session_id).detail()


@app.delete("/api/v1/sessions/{session_id}", status_code=204)
def delete_session(session_id: uuid.UUID, p: Principal = Depends(principal)):
    _session(p, session_id)
    sessions.delete(p.sub, str(session_id))
    audit("session_delete", p.sub, session_id=str(session_id), status=204)
    return Response(status_code=204)


@app.post("/api/v1/sessions/{session_id}/messages")
async def session_message(session_id: uuid.UUID, body: SessionMessage, request: Request, p: Principal = Depends(principal)):
    require_airgap()
    await store_call(_session, p, session_id)
    return await guarded_chat(request, p, body.query, str(session_id), route="session")


@app.post("/api/v1/stream")
async def stream(body: StreamCreate, request: Request, p: Principal = Depends(principal)):
    """SSE 스트리밍 응답(text/event-stream). 용량 초과(429)·session 없음(404)은 스트림 시작 전에 반환."""
    require_airgap()
    sid = str(body.session_id) if body.session_id else None
    if sid:
        await store_call(_session, p, body.session_id)
    if body.search:
        if not env("AI_SEARCH_URL"):
            raise HTTPException(503, "Web search disabled")
        if not p.roles & search_roles():
            audit("search_denied", p.sub, route="stream", status=403)
            raise HTTPException(403, "Web search not permitted for this role")
    gate.reserve(p.sub)
    lease = Lease(gate, p.sub)
    return GuardedStream(stream_chat(p, lease, body.query, sid, getattr(request.state, "request_id", None), body.search), lease,
                         media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


@app.post("/api/v1/jobs", status_code=202)
async def create_job(body: JobCreate, p: Principal = Depends(principal)):
    require_airgap()
    sid = str(body.session_id) if body.session_id else None
    if sid:
        await store_call(_session, p, body.session_id)
    jobs.gc()
    if p.sub in gate.active_users or sum(1 for j in jobs.jobs.values() if j.owner == p.sub and j.finished_at is None):
        raise HTTPException(429, "Request capacity exceeded", headers={"Retry-After": "5"})
    if len(gate.active_users) >= 1 + env_int("AI_MAX_QUEUE", 8):
        raise HTTPException(429, "Request capacity exceeded", headers={"Retry-After": "5"})
    job = Job(p.sub, sid)
    jobs.jobs[job.id] = job
    job.task = asyncio.create_task(_run_job(job, body.query))
    await asyncio.sleep(0)  # gate에 등록되도록 한 번 양보
    return job.view()


@app.get("/api/v1/jobs/{job_id}")
def get_job(job_id: uuid.UUID, p: Principal = Depends(principal)):
    return jobs.get(p.sub, str(job_id)).view()


@app.delete("/api/v1/jobs/{job_id}")
async def cancel_job(job_id: uuid.UUID, p: Principal = Depends(principal)):
    job = jobs.get(p.sub, str(job_id))
    if job.finished_at is None and job.task:
        job.task.cancel()
        try:
            await job.task
        except asyncio.CancelledError:
            pass
    return job.view()
