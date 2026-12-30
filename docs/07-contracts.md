# API and data contracts (v0.3-dev)
모든 경로(health 제외)는 Bearer access token 필요. 오류 본문은 `{"detail": "..."}`이며 내부 원인(스택, 내부 URL)을 노출하지 않는다.

| Method | Path | 역할 | 설명 |
|---|---|---|---|
| GET | /healthz | - | 프로세스 생존 |
| GET | /readyz | - | Ollama 도달 + 고정 모델(+선택 digest) 존재. 실패 503 `{"status":"not_ready"}` |
| GET | /api/v1/me | 모든 역할 | `{sub, roles}` |
| DELETE | /api/v1/me/data | 모든 역할 | 본인 session/메시지 전체 삭제, 미완료 job 취소 → `{deleted_sessions}`. 진행 중 요청 있으면 409 |
| GET | /v1/models | 모든 역할 | 고정 모델 1개 |
| GET | /api/v1/plugins | 모든 역할 | version 플러그인 활성 여부, external_search=false |
| GET | /api/v1/queue | 모든 역할 | `{running, waiting, capacity, my_position}` (타 사용자 식별자 없음) |
| POST | /api/v1/query | 모든 역할 / version은 engineer+ | `{"mode":"chat"\|"version","query":"..."}` 동기 응답 |
| POST/GET | /api/v1/sessions | 모든 역할 | 본인 session 생성/목록 |
| GET/DELETE | /api/v1/sessions/{uuid} | owner | 상세/삭제, 타인 404 |
| POST | /api/v1/sessions/{uuid}/messages | owner | `{"query"}` history 포함 추론 |
| POST | /api/v1/stream | 모든 역할 | `{"query", "session_id"?}` → `text/event-stream` (아래 SSE) |
| POST | /api/v1/jobs | 모든 역할 | `{"query", "session_id"?}` → 202 `{id,status,position}` |
| GET/DELETE | /api/v1/jobs/{uuid} | owner | 상태(queued/running/succeeded/failed/cancelled) / 취소 |

상태 코드: 401 인증 실패·폐기된 세션, 403 역할 부족, 404 없음/타인 소유, 409 session 한도, 413 본문 초과,
422 스키마 위반(미정의 필드 포함), 429 사용자당 동시 1건 또는 queue 가득(Retry-After), 499 클라이언트 연결 종료,
502 모델 오류/빈 답변, 503 설정·IdP·snapshot 불가 또는 queue 대기 시간 초과(Retry-After), 504 추론 시간 초과.

요청 제약: 미정의 필드 거부(`url`, `model`, `tools`, `system`, `owner` 등). query 최대 4000자. 본문 최대 64KiB.
클라이언트가 URL·모델·도구·owner를 지정할 수 없다. AI_MODE != airgap이면 모든 추론 경로 503.

Queue: 단일 프로세스 FIFO, 동시 추론 1, 대기 AI_MAX_QUEUE(8), 사용자당 1건. 연결 종료/작업 취소/시간 초과 시 Ollama HTTP 연결을 닫아 생성을 중단한다.

응답 헤더: `X-Request-ID`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, CSP `default-src 'none'`.

감사 로그(`private_ai.audit`, JSON): ts, event, subject(HMAC 가명), request_id/job_id/session_id, route, status, queue_ms, infer_ms, prompt_chars, answer_chars, done_reason. 본문/토큰 미기록.

SSE 이벤트(`event:` + JSON `data:`): `queued {request_id, position}` → `start {queue_ms}` → `token {text}`* → `done {done_reason, answer_chars, queue_ms, infer_ms}` 또는 `error {status, detail}`.
429(용량)·404(session)·422는 스트림 시작 전 HTTP 상태로 반환. 클라이언트가 연결을 끊으면 Ollama 연결을 즉시 닫아 생성 중단, GPU 슬롯 해제. session 지정 시 완료된 답변만 저장.

세션 저장: `AI_SESSION_BACKEND=memory`(기본) 또는 `postgres`(RLS, PG* 환경 변수). /readyz는 postgres 백엔드면 DB 연결도 확인.

Future: plugin registry
(ID+version+JSON schema+role/data class+read/write+network+approval+timeout), 공개 데이터 원본 보존.
