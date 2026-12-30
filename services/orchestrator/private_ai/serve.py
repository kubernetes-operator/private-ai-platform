"""실행 엔트리포인트. 단일 worker 고정(in-process queue). AI_TLS_CERT/AI_TLS_KEY가 있으면 HTTPS로 제공.

AI_HTTP_PORT가 있으면 같은 프로세스·같은 앱(같은 GPU queue)으로 평문 HTTP 리스너를 하나 더 연다.
용도: TLS를 종료한 Gateway → Pod 구간 전용(NetworkPolicy로 Gateway namespace만 허용). 직접 노출 금지.
access log는 끈다(URL/헤더 노출 최소화). 감사 기록은 private_ai.audit logger(메타데이터만)로 남긴다.
"""
import asyncio
import logging
import os

import uvicorn


def main():
    logging.basicConfig(level=os.getenv("AI_LOG_LEVEL", "INFO"), format="%(message)s")
    cert, key = os.getenv("AI_TLS_CERT"), os.getenv("AI_TLS_KEY")
    common = dict(workers=1, access_log=False, proxy_headers=False, server_header=False)
    host = os.getenv("AI_BIND", "127.0.0.1")
    primary = uvicorn.Config("private_ai.main:app", host=host, port=int(os.getenv("AI_PORT", "8000")),
                             ssl_certfile=cert or None, ssl_keyfile=key or None, **common)
    if not os.getenv("AI_HTTP_PORT"):
        return uvicorn.Server(primary).run()
    internal = uvicorn.Config("private_ai.main:app", host=host, port=int(os.environ["AI_HTTP_PORT"]),
                              lifespan="off", **common)

    async def both():
        await asyncio.gather(uvicorn.Server(primary).serve(), uvicorn.Server(internal).serve())

    asyncio.run(both())


if __name__ == "__main__":
    main()
