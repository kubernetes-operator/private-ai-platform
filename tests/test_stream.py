"""SSE 스트리밍 테스트 (mock Ollama)."""
import asyncio
import json

import httpx
import pytest

from private_ai import main


def events(text):
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


@pytest.fixture
def fake_stream(monkeypatch):
    calls = []

    async def gen(query, history=None):
        calls.append({"query": query, "history": history or []})
        for t in ["안", "녕"]:
            yield {"type": "token", "text": t}
        yield {"type": "done", "done_reason": "stop"}

    monkeypatch.setattr(main, "infer_stream", gen)
    return calls


def test_stream_events_and_session_persist(fresh, idp, fake_stream):
    a = idp("user-a")
    sid = fresh.post("/api/v1/sessions", json={}, headers=a).json()["id"]
    r = fresh.post("/api/v1/stream", json={"query": "인사", "session_id": sid}, headers=a)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = events(r.text)
    assert [e for e, _ in ev] == ["queued", "start", "token", "token", "done"]
    assert "".join(d["text"] for e, d in ev if e == "token") == "안녕"
    assert ev[-1][1]["done_reason"] == "stop"
    msgs = fresh.get(f"/api/v1/sessions/{sid}", headers=a).json()["messages"]
    assert [m["content"] for m in msgs] == ["인사", "안녕"]
    assert not main.gate.active_users and not main.gate.lock.locked()


def test_stream_rejections_before_start(fresh, idp, fake_stream):
    a, b = idp("user-a"), idp("user-b")
    sid = fresh.post("/api/v1/sessions", json={}, headers=a).json()["id"]
    assert fresh.post("/api/v1/stream", json={"query": "x", "session_id": sid}, headers=b).status_code == 404
    main.gate.reserve("user-a")  # 이미 진행 중인 요청이 있는 상태
    assert fresh.post("/api/v1/stream", json={"query": "x"}, headers=a).status_code == 429
    main.gate.release("user-a", False)
    assert fresh.post("/api/v1/stream", json={"query": "x", "tools": []}, headers=a).status_code == 422
    assert fake_stream == []


def test_stream_timeout_and_empty_answer(fresh, idp, monkeypatch):
    a = idp("user-a")
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "1")

    async def slow(query, history=None):
        yield {"type": "token", "text": "a"}
        await asyncio.sleep(5)

    monkeypatch.setattr(main, "infer_stream", slow)
    ev = events(fresh.post("/api/v1/stream", json={"query": "x"}, headers=a).text)
    assert ev[-1] == ("error", {"status": 504, "detail": "Request timeout"})
    assert not main.gate.active_users and not main.gate.lock.locked()

    async def empty(query, history=None):
        yield {"type": "done", "done_reason": "length"}

    monkeypatch.setattr(main, "infer_stream", empty)
    ev = events(fresh.post("/api/v1/stream", json={"query": "x"}, headers=a).text)
    assert ev[-1][1]["status"] == 502
    assert not main.gate.active_users


def _scope():
    return {"type": "http", "method": "POST", "path": "/", "headers": [], "asgi": {"version": "3.0", "spec_version": "2.4"}}


def test_lease_released_when_generator_never_starts(monkeypatch):
    """응답 시작 전 연결이 끊겨 generator가 실행되지 않아도 예약 슬롯이 해제되어야 한다."""
    async def scenario():
        g = main.Gate()
        monkeypatch.setattr(main, "gate", g)
        g.reserve("user-a")
        lease = main.Lease(g, "user-a")
        p = main.Principal(sub="user-a", roles={"user"})
        resp = main.GuardedStream(main.stream_chat(p, lease, "q", None, "rid"), lease, media_type="text/event-stream")

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            raise OSError("client gone")

        with pytest.raises(Exception):
            await resp(_scope(), receive, send)
        assert "user-a" not in g.active_users and not g.lock.locked()

    asyncio.run(scenario())


@pytest.mark.parametrize("spec", ["2.4", "2.3"])
def test_disconnect_mid_stream_releases_gpu(monkeypatch, spec):
    """2.4+: 서버(uvicorn)가 send에서 OSError로 종료를 알림. 2.3: http.disconnect 메시지."""
    cancelled = []

    async def endless(query, history=None):
        try:
            while True:
                yield {"type": "token", "text": "t"}
                await asyncio.sleep(0.05)
        finally:
            cancelled.append(True)

    monkeypatch.setattr(main, "infer_stream", endless)

    async def scenario():
        g = main.Gate()
        monkeypatch.setattr(main, "gate", g)
        g.reserve("user-a")
        lease = main.Lease(g, "user-a")
        p = main.Principal(sub="user-a", roles={"user"})
        resp = main.GuardedStream(main.stream_chat(p, lease, "q", None, "rid"), lease, media_type="text/event-stream")
        sent = []
        scope = _scope()
        scope["asgi"]["spec_version"] = spec

        async def receive():
            if spec == "2.4":
                await asyncio.sleep(60)
            await asyncio.sleep(0.3)
            return {"type": "http.disconnect"}

        async def send(message):
            if spec == "2.4" and len(sent) >= 5:
                raise OSError("client disconnected")
            sent.append(message)

        try:
            await asyncio.wait_for(resp(scope, receive, send), 5)
        except Exception as exc:  # 2.4: Starlette ClientDisconnect 전파
            assert spec == "2.4", exc
        assert any(b"event: token" in m.get("body", b"") for m in sent)
        assert not g.lock.locked() and not g.active_users and g.running is None
        assert cancelled == [True]

    asyncio.run(scenario())


def test_infer_stream_parses_ndjson(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test.invalid:11434")
    seen = {}
    lines = [{"message": {"content": "A"}, "done": False}, {"message": {"content": "B"}, "done": False},
             {"message": {"content": ""}, "done": True, "done_reason": "stop"}]

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())

    real = httpx.AsyncClient
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def collect():
        return [e async for e in main.infer_stream("q")]

    out = asyncio.run(collect())
    assert out == [{"type": "token", "text": "A"}, {"type": "token", "text": "B"}, {"type": "done", "done_reason": "stop"}]
    assert seen["body"]["stream"] is True and seen["body"]["think"] is False

    def err(request):
        return httpx.Response(200, content=json.dumps({"error": "internal /root path"}).encode())

    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(err), **kw))
    with pytest.raises(main.HTTPException) as exc:
        asyncio.run(collect())
    assert exc.value.status_code == 502


def test_stream_audit_has_no_content(fresh, idp, fake_stream, caplog):
    import logging
    caplog.set_level(logging.INFO)
    fresh.post("/api/v1/stream", json={"query": "SYNTHETIC-SECRET-PROMPT"}, headers=idp("user-a"))
    assert "SYNTHETIC-SECRET-PROMPT" not in caplog.text and "안녕" not in caplog.text
    assert '"event":"stream"' in caplog.text


def test_stream_heartbeat_while_queued(fresh, idp, fake_stream, monkeypatch):
    """GPU 대기 중 주기적 queued 이벤트(Gateway idle timeout 방지), 대기 해제 후 정상 생성."""
    async def slow(query, history=None):
        await asyncio.sleep(0.5)
        return {"model": "m", "answer": "b", "sources": [], "done_reason": "stop"}

    monkeypatch.setattr(main, "infer", slow)
    monkeypatch.setenv("AI_SSE_HEARTBEAT_SECONDS", "0.1")
    assert fresh.post("/api/v1/jobs", json={"query": "hold gpu"}, headers=idp("user-b")).status_code in (200, 202)
    r = fresh.post("/api/v1/stream", json={"query": "x"}, headers=idp("user-a"))
    names = [e for e, _ in events(r.text)]
    assert names.count("queued") >= 3 and names[-1] == "done" and names.index("start") > names.index("queued")
    assert not main.gate.active_users and not main.gate.lock.locked()
