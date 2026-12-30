# Validation results

## 2026-12-14 메모리 누수 수정 확인 (lab, 0.4.1-dev)
| 구분 | 결과 |
|---|---|
| 수정 전(0.4.0-dev) | 약 2MiB/분 증가, 512Mi 한도 도달로 약 3시간마다 재시작(5일 41회, exit 137) |
| 수정 후(0.4.1-dev) | 27분 관찰: 56→57MiB 유지, 재시작 0회(이후 0.5.0-dev 배포로 Pod 교체되어 관찰 종료) |

## 2026-12-09 v0.4-dev
| 구분 | 결과 |
|---|---|
| `make test` | **80 passed** |
| `make test-pg` | **9 passed**: purger 비특권(super/bypassrls 없음), title/content/messages 조회·UPDATE·INSERT 거부, dry-run 미삭제, apply 시 삭제 계정 session 삭제 + messages CASCADE(RLS 하 동작), 존재 계정 데이터 유지, TTL 만료 삭제, PostgreSQL 백엔드 셀프 삭제 격리 |
| 단위 | IdP 페이지 조회(1203명), count 불일치/0명/토큰 실패 중단, 대량 삭제 한도, 셀프 삭제 A/B 격리·job 취소·진행 중 409 |
| Lab | 0.4.0-dev 배포, /readyz ready, CronJob 생성 |
| Lab E2E (2026-12-14) | **28/28 passed** (셀프 삭제 3항목 포함) |
| Lab purge dry-run (2026-12-14) | IdP 0명일 때 중단(안전장치 동작) → 테스트 계정 생성 후 `idp_users 1, db_owners 2, orphan_owners 2, expired_sessions 1`, 삭제 없음 |
| Lab purge apply 1회 (2026-12-14, 승인) | 삭제 계정 2명의 session 2개 삭제, messages 8→0(CASCADE), 존재 계정 영향 없음, CronJob은 dry-run 유지 |

## 2026-12-09 v0.3-dev
| 구분 | 명령 | 결과 |
|---|---|---|
| Unit/보안/스트리밍 | `make test` | **73 passed** (v0.2 59 + 스트리밍 8 + PostgreSQL 6, docker 이미지 있을 때) |
| PostgreSQL RLS | `make test-pg` | **6 passed** (postgres:18.7 임시 컨테이너, 테스트 후 삭제) |
| Ollama live | `make test-live` (port-forward) | **8 passed**: 스트리밍 TTFT 0.20s, 20 token 후 중단 → 다음 요청 1.07s; 동시 10명 9 성공 + 1건 429, p95 대기 1445ms |
| Lab DB | orchestrator Pod에서 조회 | pai_app(super=f, bypassrls=f), TLSv1.3, sessions/messages FORCE RLS, 컨텍스트 없을 때 0행 |
| Lab Ollama 변경 | 조회 | NodePort 30947 닫힘, ClusterIP 경유 orchestrator 200, Ollama env 인식(NO_CLOUD/NUM_PARALLEL/MAX_LOADED), 모델 digest 유지, open-webui 오류 로그 없음 |
| 이미지 | `docker build --network=none` | 0.3.0-dev 성공, psycopg/libpq 18 포함 |

테스트로 발견·수정한 결함: (1) SSE 스트림이 yield 지점에서 닫힐 때 내부 Ollama 스트림 미종료, (2) psycopg 비-autocommit 연결에서 `transaction()`이 SAVEPOINT가 되어 SET LOCAL 잔존, (3) render.sh가 out/의 CA·백업 삭제.
Lab E2E (`keycloak_lifecycle_test.py --restart-check`, 운영자 실행): **28/28 통과** — 기존 21개 + SSE 스트리밍(queued→start→token→done, session 저장), B의 A session 스트리밍 404, 스트림 중단 후 GPU 슬롯 해제, orchestrator 재시작 후 Ready·session/메시지 유지(PostgreSQL)·B 접근 불가.
미실행: open-webui 기능 점검(로그 확인만).

## 2026-12-09 v0.2-dev (개발 호스트 + lab 클러스터, 합성 데이터만 사용)
환경: Python 3.14.4, fastapi 0.166.0, PyJWT 2.15.1, httpx 0.29.0, pytest 9.2.0 / K8s v1.34.3, Cilium, cert-manager / Ollama 0.20.7, gemma4:e2b Q4_K_M, RTX 4060 8GB(playcekubewrk02).

| 구분 | 명령 | 결과 |
|---|---|---|
| Unit/보안 | `make test` | **59 passed** (기존 16 + 신규 43) |
| Ollama live | `AI_LIVE_OLLAMA_URL=... make test-live` | **7 passed** |
| 스크립트 문법 | `bash -n`, `py_compile` | 통과 |
| 매니페스트 렌더 | `make lint-manifests` | 통과 |
| 이미지 오프라인 빌드 | `docker build --network=none` | 성공, uid 10001, pip 제거, read-only/no-network 기동 시 /healthz 200, 무인증 401 |

Live Ollama 실측 (max output 32~64 tokens, 측정 시점 다른 사용자 부하 미통제)
- 단건 왕복 0.3~2.7s (모델 로드 여부에 따라 변동)
- 동시 5명: 전원 성공, 동시 추론 최대 1, 대기 p50 367~2440ms / p95 561~2893ms
- 동시 10명: 9 성공 + 1건 429(용량 1+8), 대기 p50 1352~2540ms / p95 2134~4404ms
- timeout(2s): 504 반환, slot 해제. Ollama 로그에 해당 요청이 1.98s에 종료(500) → 생성 중단 확인
- 취소(3s 시점): slot 해제, Ollama 로그 2.98s 종료, 다음 요청 0.2~1.8s
- 발견: system prompt 사용 시 gemma4가 thinking으로 num_predict 소진 → 빈 답변(done_reason=length). `think:false`로 수정 후 정상

Lab 클러스터 (`private-ai-lab`)
- Keycloak 26.8.2 기동, realm `private-ai` import 성공, issuer `https://<lab-host>:30843/realms/private-ai`, PKCE S256 지원
- Orchestrator: /readyz ready(모델 digest 일치), 무인증 401, 내부 JWKS(TLS, lab CA) 조회 성공
- NetworkPolicy: Ollama 200 / 1.1.1.1, example.com, open-webui, kubernetes API 차단
- 계정 수명주기 E2E(`scripts/lab/keycloak_lifecycle_test.py`, 운영자 실행, 합성 계정 labtest-a/b/c): **21/21 통과** (2026-12-09 3차 실행)
  - direct access grant 차단, 임시 비밀번호 → 변경 화면 강제, PKCE 로그인, 클레임(sub/aud/azp/typ, iss), access token 수명 300s
  - user 역할 /me, 역할 없는 계정 403, user의 version 조회 403
  - 실제 Ollama session 대화, B의 A session 조회/메시지 추가 404, 목록 격리
  - 그룹 추가 → engineer 반영 → version 허용, 그룹 제거 → 403
  - 비활성화: 신규 로그인·refresh 불가, 기존 토큰 33s 이내 API 401(userinfo), 재활성화 후 로그인
  - 관리자 강제 로그아웃 후 기존 토큰 401
  - 계정 삭제 후 로그인 불가, 테스트 계정 자동 정리
  - 수정 이력: 1차 실패(Keycloak 26 required-action 302 리다이렉트 미추적) → 수정, 2차 삭제 단계 실패(master admin-cli 토큰 60s 만료) → 재발급 로직 추가

미실행: GPU VRAM/OOM·장시간 부하, 패킷 레벨 egress 증거, Desktop 빌드, 의존성 CVE 스캔/SBOM, 외부 collector, 침투 테스트, PostgreSQL RLS.

## v0.1 (이전)
16 passed (synthetic RSA tokens, mocked inference, roles, snapshot, queue/cancel, JWT claims). Real cluster items not run.
