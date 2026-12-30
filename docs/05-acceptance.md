# Acceptance test gates
상태: [x] 검증됨(근거: TEST_RESULTS.md) · [~] 부분/lab 검증 · [ ] 미검증. 운영 인증 아님.

- [x] OIDC valid/expired/wrong issuer/audience/client/type/signature, alg none/HS256, 빈 sub; missing role rejected. (unit, synthetic RS256)
- [x] Create users A/B, temporary password change, login, group assignment, disable, revoke, delete, verify token lifetime. (lab Keycloak 26.8.2, 28/28 통과(스트리밍·재시작 후 영속성 포함). MFA·복구 절차·운영 IdP 구성은 별도 미검증)
- [x] A cannot access B sessions/jobs/streams; IDOR tests. (unit + PostgreSQL RLS 직접 SQL 검증 + lab E2E. documents·reports·cache는 기능 미구현)
- [~] 1/5/10 simultaneous requests; single model inference; queue rejection, timeout/cancellation. (실제 Ollama/RTX 4060 live test 통과. GPU OOM·VRAM·tokens/s 장시간 측정 및 open-webui 공존 부하는 미검증)
- [~] Internet/DNS/cloud/telemetry blocked from workloads. (lab ns: orchestrator egress 1.1.1.1/example.com/K8s API/open-webui 차단 확인. 패킷/egress 로그 증거, 클라이언트·Ollama 측 차단은 미검증)
- [x] Invalid snapshot signature, malformed JSON, stale package/rollback rejection; bundle tamper/extra file/symlink rejection; no direct external request. (unit, openssl 임시 키)
- [ ] Unapproved plugins, prompt injection, SSRF/redirect/rebinding, credential leakage blocked before enabling external features. (외부 기능 미구현 → 비활성 상태 유지. 미정의 필드·redirect 거부만 unit 검증)
- [~] No logs with prompt/password/token. (unit: 감사 로그 검사. 접근/감사 로그 분리 저장은 미구현)
- [~] Offline rebuild from approved artifacts. (`docker build --network=none` + wheelhouse SHA256 검증 성공. 서명/백업/재설치는 미검증)
- [ ] Desktop on Windows ARM64 and AMD64, macOS arm64 and Linux; PKCE, token storage, logout, no remote assets. (CLI PKCE만 구현)
- [ ] Version report compares exact official tag YAML/config, not guesses; failed collection clearly marked.
