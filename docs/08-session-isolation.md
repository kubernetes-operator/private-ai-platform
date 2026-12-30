# 사용자별 Session 및 데이터 격리 설계

## 1. 원칙
| 항목 | 규칙 |
|---|---|
| 소유자 식별 | 서버가 검증한 access token의 `sub`만 사용. 요청 본문/헤더/경로의 owner 값은 받지 않음(`extra="forbid"`) |
| 객체 접근 | 모든 조회·수정·삭제는 `(owner, id)` 쌍으로 수행. 타인 소유는 **404**(존재 여부 비노출) |
| 관리자 | 관리자 역할도 타 사용자 대화 열람 API 없음. 감사 로그는 메타데이터만 |
| 모델 context | session history는 해당 owner의 session에서만 구성. 사용자 간 공유 캐시 없음 |
| 동시성 | 사용자당 동시 1건(queue gate) → 같은 session에 경합 쓰기 없음 |
| 식별자 | UUIDv4. 경로 파라미터는 UUID 타입 검증(경로 조작 차단) |
| 로그 | prompt/answer/token 미기록. subject는 HMAC 가명 |

## 2. Phase 1 구현 (비영속, in-memory)
`services/orchestrator/private_ai/sessions.py`의 `SessionStore`
- 저장 구조: `owner → {session_id → Session}`. 다른 owner의 dict는 구조적으로 조회 불가.
- 한도: 사용자당 session 20, session당 메시지 40, TTL 24h (`AI_MAX_SESSIONS_PER_USER`, `AI_MAX_MESSAGES_PER_SESSION`, `AI_SESSION_TTL_SECONDS`).
- history는 최근 user/assistant 쌍 단위로 `AI_HISTORY_CHARS`(기본 6000자) 이내.
- 성공한 추론만 저장. 프로세스 재시작 시 소멸(단일 replica 전제).

API
| Method | Path | 설명 |
|---|---|---|
| POST | /api/v1/sessions | 생성 `{title?}` → 201 |
| GET | /api/v1/sessions | 본인 목록 |
| GET | /api/v1/sessions/{id} | 본인 상세(메시지 포함), 타인 404 |
| DELETE | /api/v1/sessions/{id} | 삭제 204 |
| POST | /api/v1/sessions/{id}/messages | `{query}` → history 포함 추론 |
| POST | /api/v1/jobs | 비동기 추론 `{query, session_id?}` → 202 |
| GET/DELETE | /api/v1/jobs/{id} | 상태 조회 / 취소 (owner 검사) |
| GET | /api/v1/queue | 집계 수치 + 본인 순번만 |

## 3. Phase 2 영속 저장 (PostgreSQL RLS) — 구현·lab 배포
코드: `private_ai/sessions_pg.py` (`AI_SESSION_BACKEND=postgres`). 스키마: `deploy/sql/000_init_roles.sh` + `deploy/sql/schema/001_sessions_rls.sql`.
- 테이블: `sessions(id uuid pk, owner_sub text, ...)`, `messages(id, session_id fk, owner_sub, role, content, created_at)`.
  messages에도 `owner_sub`를 중복 저장해 RLS 조건을 단순화(조인 없이 판정).
- 런타임 역할 `pai_app`: 테이블 소유자 아님, `BYPASSRLS` 없음. `ALTER TABLE ... FORCE ROW LEVEL SECURITY`.
- 요청마다 트랜잭션 시작 → `set_config('pai.sub', <검증된 sub>, true)`(= SET LOCAL) → 쿼리. pool 연결은 autocommit으로 고정해 `transaction()`이 항상 최상위 트랜잭션이 되게 한다(SAVEPOINT 안에서는 SET LOCAL이 바깥 트랜잭션 끝까지 남는 것을 테스트로 확인). 정책 `owner_sub = current_setting('pai.sub', true)`.
  `SET LOCAL`이라 connection pool 재사용 시 누출 없음. 미설정이면 `NULL` → 0행.
- 애플리케이션 계층 검사(현재 SessionStore와 동일 인터페이스)와 RLS를 **이중**으로 적용.
- 삭제: 사용자 요청 삭제 즉시 hard delete, 계정 삭제 시 보존 정책 승인 후 일괄 삭제 배치(IdP 이벤트 연동은 Phase 4).
- 암호화: 디스크/백업 암호화는 인프라에서. 컬럼 단위 암호화는 검색 요구 확정 후 결정.
- 검증됨(`make test-pg`, postgres:18.7): pai_app 비superuser/BYPASSRLS 없음, FORCE RLS, 컨텍스트 미설정 0행, 타인 컨텍스트 조회·수정·삭제 0행, 타인 session에 메시지 INSERT 거부, owner 변경 UPDATE 거부, RLS 해제 DDL 거부, pool 재사용 시 누출 없음, API 경유 A/B 격리.
- 접속: TLS verify-full(lab CA), scram-sha-256, 비밀번호는 Secret → `PGPASSWORD` 환경 변수만.
- 데이터 삭제
  - 사용자 본인: `DELETE /api/v1/me/data` (앱 경로, RLS 적용).
  - 삭제된 계정/만료: CronJob `pai-purger` (`private_ai/purge.py`). 별도 DB 역할 `pai_purger`(SELECT(id, owner_sub, updated_at) + DELETE, 전용 정책, 내용 열람 불가, BYPASSRLS 없음)와 Keycloak view-users 전용 서비스 클라이언트 사용. orchestrator에는 IdP 관리 권한을 주지 않는다. messages는 FK CASCADE로 삭제(RLS 하에서 동작 확인).
  - 안전장치: 기본 dry-run, IdP 목록 불일치/0명 중단, 대량 삭제 비율·개수 한도, disabled 계정 유지.
- 미구현: 백업/암호화, HA, 감사용 삭제 증적 보관 정책.

## 4. 남은 위험
- memory 백엔드: 재시작 시 대화 손실. postgres 백엔드도 queue/job은 프로세스 내 상태 → 여전히 1 replica 필수(Valkey 분산 queue는 Phase 4).
- 메모리 상한은 한도로만 제어(사용자 수 × 20 × 40 메시지 × 최대 4000자). 사용자 수가 많으면 PostgreSQL 전환 필요.
- 동일 GPU/Ollama를 open-webui 등 다른 경로가 공유하면 이 queue를 우회한다(§ docs/03-security.md).
