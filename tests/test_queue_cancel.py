"""단일 GPU queue 안정성, timeout, 취소 테스트 (mock 추론)."""
import asyncio

import httpx
import pytest
from fastapi import HTTPException

from private_ai import main


def run(coro):
    return asyncio.run(coro)


def test_single_inference_at_a_time_and_fifo(monkeypatch):
    monkeypatch.setenv("AI_MAX_QUEUE", "8")

    async def scenario():
        g = main.Gate()
        running, peak, order = 0, 0, []

        def make(name):
            async def f():
                nonlocal running, peak
                running += 1
                peak = max(peak, running)
                order.append(name)
                await asyncio.sleep(0.01)
                running -= 1
                return name
            return f

        users = [f"u{i}" for i in range(9)]
        tasks = []
        for u in users:
            tasks.append(asyncio.create_task(g.execute(u, make(u))))
            await asyncio.sleep(0)
        results = await asyncio.gather(*tasks)
        assert peak == 1
        assert order == users  # FIFO
        assert results == users
        assert not g.active_users and not g.waiting and g.running is None and not g.lock.locked()
        assert g.stats["completed"] == 9

    run(scenario())


def test_capacity_10_users_rejects_overflow(monkeypatch):
    monkeypatch.setenv("AI_MAX_QUEUE", "8")

    async def scenario():
        g = main.Gate()
        release = asyncio.Event()

        async def f():
            await release.wait()
            return 1

        tasks = [asyncio.create_task(g.execute(f"u{i}", f)) for i in range(9)]
        await asyncio.sleep(0.01)
        with pytest.raises(HTTPException) as exc:
            await g.execute("u-overflow", f)
        assert exc.value.status_code == 429 and exc.value.headers["Retry-After"]
        assert g.stats["rejected"] == 1
        release.set()
        assert sum(await asyncio.gather(*tasks)) == 9

    run(scenario())


def test_inference_timeout_releases_gpu(monkeypatch):
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "1")

    async def scenario():
        g = main.Gate()

        async def slow():
            await asyncio.sleep(5)

        with pytest.raises(HTTPException) as exc:
            await g.execute("a", slow)
        assert exc.value.status_code == 504
        assert not g.lock.locked() and not g.active_users
        # 다음 사용자는 즉시 처리
        async def ok():
            return "ok"
        assert await g.execute("b", ok) == "ok"

    run(scenario())


def test_queue_wait_timeout_does_not_block_others(monkeypatch):
    monkeypatch.setenv("AI_QUEUE_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "10")

    async def scenario():
        g = main.Gate()
        release = asyncio.Event()

        async def hold():
            await release.wait()
            return "held"

        holder = asyncio.create_task(g.execute("a", hold))
        await asyncio.sleep(0.01)
        with pytest.raises(HTTPException) as exc:
            await g.execute("b", hold)
        assert exc.value.status_code == 503
        assert "b" not in g.active_users and g.waiting == []
        release.set()
        assert await holder == "held"
        assert g.stats["queue_timeout"] == 1

    run(scenario())


def test_cancel_while_waiting_and_running(monkeypatch):
    async def scenario():
        g = main.Gate()
        started = asyncio.Event()

        async def long():
            started.set()
            await asyncio.sleep(60)

        running = asyncio.create_task(g.execute("a", long))
        await started.wait()
        waiting = asyncio.create_task(g.execute("b", long))
        await asyncio.sleep(0.01)
        assert g.position("b") == 1 and g.position("a") == 0
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert "b" not in g.active_users and g.waiting == []
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert not g.lock.locked() and not g.active_users and g.running is None
        assert g.stats["cancelled"] == 2

    run(scenario())


def test_model_error_releases_slot(monkeypatch):
    async def scenario():
        g = main.Gate()

        async def bad():
            raise HTTPException(502, "Local model unavailable")

        with pytest.raises(HTTPException):
            await g.execute("a", bad)
        assert not g.lock.locked() and not g.active_users

    run(scenario())


def test_infer_uses_fixed_model_no_proxy_no_redirect(monkeypatch):
    """Ollama 호출 payload가 고정 모델/옵션만 사용하고 응답 이상 시 502로 숨기는지 확인."""
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test.invalid:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "gemma4:e2b")
    seen = {}

    def handler(request: httpx.Request):
        import json
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "합성 응답"}, "done_reason": "stop"})

    real = httpx.AsyncClient

    def patched(**kw):
        assert kw["trust_env"] is False and kw["follow_redirects"] is False
        return real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(main.httpx, "AsyncClient", patched)
    out = run(main.infer("질문", [{"role": "user", "content": "이전"}, {"role": "assistant", "content": "답"}]))
    assert out["answer"] == "합성 응답"
    assert seen["url"].endswith("/api/chat")
    assert seen["body"]["model"] == "gemma4:e2b" and seen["body"]["stream"] is False
    assert [m["role"] for m in seen["body"]["messages"]] == ["system", "user", "assistant", "user"]
    assert "tools" not in seen["body"] and seen["body"]["think"] is False

    def empty(request):
        return httpx.Response(200, json={"message": {"content": "", "thinking": "x" * 100}, "done_reason": "length"})
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(empty), **kw))
    with pytest.raises(HTTPException) as exc:
        run(main.infer("x"))
    assert exc.value.status_code == 502

    def bad(request):
        return httpx.Response(500, text="internal stack trace /root/.ollama secret path")
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(bad), **kw))
    with pytest.raises(HTTPException) as exc:
        run(main.infer("x"))
    assert exc.value.status_code == 502 and "ollama" not in exc.value.detail.lower()

    def redirect(request):
        return httpx.Response(302, headers={"Location": "https://example.invalid/"})
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(redirect), **kw))
    with pytest.raises(HTTPException) as exc:
        run(main.infer("x"))
    assert exc.value.status_code == 502


def test_ollama_url_must_be_plain(monkeypatch):
    for bad in ["file:///etc/passwd", "http://user:pw@host:11434", "http://host:11434/?x=1", ""]:
        monkeypatch.setenv("OLLAMA_URL", bad)
        with pytest.raises(HTTPException) as exc:
            run(main.infer("x"))
        assert exc.value.status_code == 503


def test_job_cancel_via_api(fresh, idp, monkeypatch):
    started = []

    async def slow(query, history=None):
        started.append(query)
        await asyncio.sleep(30)

    monkeypatch.setattr(main, "infer", slow)
    a = idp("user-a")
    jid = fresh.post("/api/v1/jobs", json={"query": "long"}, headers=a).json()["id"]
    # 동일 사용자 동시 2건 거부
    assert fresh.post("/api/v1/jobs", json={"query": "again"}, headers=a).status_code == 429
    r = fresh.delete(f"/api/v1/jobs/{jid}", headers=a)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert not main.gate.active_users and not main.gate.lock.locked()
    # 취소 후 새 작업 가능
    monkeypatch.setattr(main, "infer", lambda q, h=None: asyncio.sleep(0, {"answer": "ok", "sources": []}))
    assert fresh.post("/api/v1/jobs", json={"query": "after"}, headers=a).status_code == 202


def test_job_completes(fresh, idp, mock_model):
    a = idp("user-a")
    jid = fresh.post("/api/v1/jobs", json={"query": "q"}, headers=a).json()["id"]
    for _ in range(50):
        body = fresh.get(f"/api/v1/jobs/{jid}", headers=a).json()
        if body["status"] == "succeeded":
            break
    assert body["status"] == "succeeded" and body["result"]["answer"] == "answer-1"


def test_client_disconnect_cancels_inference(monkeypatch):
    """요청 연결이 끊기면 대기/추론 task가 취소되는지 run_until_disconnect 단위 검증."""
    monkeypatch.setenv("AI_DISCONNECT_POLL_SECONDS", "0.01")

    class FakeRequest:
        def __init__(self):
            self.calls = 0

        async def is_disconnected(self):
            self.calls += 1
            return self.calls > 2

    async def scenario():
        g = main.Gate()
        cancelled = asyncio.Event()

        async def long():
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        with pytest.raises(HTTPException) as exc:
            await main.run_until_disconnect(FakeRequest(), g.execute("a", long))
        assert exc.value.status_code == 499
        assert cancelled.is_set() and not g.lock.locked() and not g.active_users

    run(scenario())
