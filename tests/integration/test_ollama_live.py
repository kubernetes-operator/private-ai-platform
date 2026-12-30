"""실제 Ollama 연동 테스트 (opt-in). 합성 prompt만 사용한다.

실행: AI_LIVE_OLLAMA_URL=http://<ollama-host>:11434 make test-live
기존 Ollama 설정은 변경하지 않으며 /api/tags, /api/chat만 호출한다.
"""
import asyncio
import os
import statistics
import time

import httpx
import pytest
from fastapi import HTTPException

from private_ai import main

LIVE = os.getenv("AI_LIVE_OLLAMA_URL")
pytestmark = pytest.mark.skipif(not LIVE, reason="AI_LIVE_OLLAMA_URL not set")


@pytest.fixture(autouse=True)
def live_env(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", LIVE or "")
    monkeypatch.setenv("OLLAMA_MODEL", os.getenv("OLLAMA_MODEL", "gemma4:e2b"))
    monkeypatch.setenv("AI_MAX_OUTPUT", "64")
    monkeypatch.setenv("AI_CONTEXT", "4096")


def test_model_present():
    tags = httpx.get(LIVE + "/api/tags", timeout=10, trust_env=False).json()
    assert any(m["name"] == os.getenv("OLLAMA_MODEL", "gemma4:e2b") for m in tags["models"])


def test_chat_roundtrip():
    t = time.monotonic()
    out = asyncio.run(main.infer("1+1은 무엇인가? 숫자만 답하라."))
    print(f"\nlatency_s={time.monotonic() - t:.2f} done_reason={out['done_reason']}")
    assert out["answer"].strip()


def test_inference_timeout_releases_slot(monkeypatch):
    monkeypatch.setenv("AI_MAX_OUTPUT", "2048")
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "2")

    async def scenario():
        g = main.Gate()
        with pytest.raises(HTTPException) as exc:
            await g.execute("live-a", lambda: main.infer("쿠버네티스 역사를 아주 길게 설명하라."))
        assert exc.value.status_code == 504
        assert not g.lock.locked() and not g.active_users

    asyncio.run(scenario())


def test_cancel_then_next_request_is_fast(monkeypatch):
    """취소 후 Ollama가 이전 생성을 계속하면 다음 요청이 지연된다. 짧은 응답 시간으로 중단을 간접 확인.
    직접 증거는 Ollama 로그(client closing the connection)로 확인한다(docs/TEST_RESULTS.md)."""
    monkeypatch.setenv("AI_MAX_OUTPUT", "2048")

    async def scenario():
        g = main.Gate()
        long = asyncio.create_task(g.execute("live-a", lambda: main.infer("리눅스 커널 역사를 매우 길게 설명하라.")))
        await asyncio.sleep(3)
        long.cancel()
        with pytest.raises(asyncio.CancelledError):
            await long
        assert not g.lock.locked() and not g.active_users
        os.environ["AI_MAX_OUTPUT"] = "16"
        t = time.monotonic()
        await g.execute("live-b", lambda: main.infer("안녕이라고만 답하라."))
        return time.monotonic() - t

    elapsed = asyncio.run(scenario())
    print(f"\nnext_request_s={elapsed:.2f}")
    assert elapsed < 20


@pytest.mark.parametrize("users", [1, 5, 10])
def test_concurrent_users_single_inference(monkeypatch, users):
    monkeypatch.setenv("AI_MAX_QUEUE", "8")
    monkeypatch.setenv("AI_MAX_OUTPUT", "32")

    async def scenario():
        g = main.Gate()
        running, peak, waits = 0, 0, []

        def call(i):
            async def f():
                nonlocal running, peak
                running += 1
                peak = max(peak, running)
                try:
                    return await main.infer(f"{i}+{i}은? 숫자만.")
                finally:
                    running -= 1
            return f

        async def one(i):
            m = {}
            try:
                await g.execute(f"live-{i}", call(i), m)
                waits.append(m["queue_ms"])
                return "ok"
            except HTTPException as e:
                return e.status_code

        results = await asyncio.gather(*(one(i) for i in range(users)))
        return results, peak, waits, g

    results, peak, waits, g = asyncio.run(scenario())
    p95 = sorted(waits)[max(0, int(len(waits) * 0.95) - 1)] if waits else 0
    print(f"\nusers={users} results={results} peak={peak} wait_ms_p50={statistics.median(waits) if waits else 0} p95={p95}")
    assert peak == 1
    assert results.count("ok") == min(users, 9)
    assert results.count(429) == max(0, users - 9)
    assert not g.active_users and not g.lock.locked()


def test_stream_tokens_and_abort():
    """실제 Ollama 스트리밍: token이 순차 도착하고, 중간에 닫으면 생성이 중단되어 다음 요청이 즉시 처리된다."""
    async def scenario():
        os.environ["AI_MAX_OUTPUT"] = "1024"
        gen = main.infer_stream("쿠버네티스 구성요소를 길게 나열하라.")
        tokens, t0 = 0, time.monotonic()
        first = None
        async for ev in gen:
            if ev["type"] == "token":
                tokens += 1
                first = first or time.monotonic() - t0
            if tokens >= 20:
                break
        await gen.aclose()
        os.environ["AI_MAX_OUTPUT"] = "16"
        t1 = time.monotonic()
        out = await main.infer("안녕이라고만 답하라.")
        return first, tokens, time.monotonic() - t1, out["answer"]

    first, tokens, next_s, answer = asyncio.run(scenario())
    print(f"\nttft_s={first:.2f} tokens={tokens} next_after_abort_s={next_s:.2f}")
    assert tokens >= 20 and answer.strip() and next_s < 20
