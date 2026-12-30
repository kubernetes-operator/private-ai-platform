# Security controls
Default deny network, allow only explicitly approved internal flows. Keep Ollama internet blocked including cloud functionality (verify installed runtime settings), no public ingress. Enforce egress at firewall, DNS, proxy and CNI; host/node traffic independently verified. Namespace alone is not a trust boundary. Auth issuer/audience/azp pinned, RSA keys via fixed TLS JWKS. Internal CA installed in server and client trust stores. No token in logs, no full prompt in audit, no external render resources, no hidden telemetry. Body size and rate limit at gateway required before exposure; JWT key-fetch abuse protection/rate limits required. Plugin inputs/results untrusted; strict schemas and allowlists; no shell, no arbitrary URL. Mode B requires separate broker, DLP + human approval for public queries, SSRF prevention including redirects/rebinding, no internal data egress. Confidential/Restricted mode external disabled. No claim of zero leakage. For high sensitivity consider separate inference instance and physical environment. Supply chain signature, digest, SBOM, offline CVE DB, approval and rollback. Account revocation gap 5 minutes maximum configured token lifetime (verify). Data backup encryption/access; PostgreSQL RLS with non-owner runtime role, FORCE RLS and subject set in each transaction (future). No actual customer documents in Claude Code or external repos.


## v0.2 lab 점검 결과 (2026-12-09, 조회만 수행, 변경 없음)
- 기존 `default/gemma4-ollama` Service가 **NodePort 30947**로 노드 IP에 노출되어 인증 없이 Ollama API 직접 호출 가능. queue/권한 우회 경로 → 운영 전 ClusterIP 전환 + Ollama ingress NetworkPolicy(orchestrator만 허용) 필요.
- `default/open-webui`가 같은 Ollama/GPU를 공유하며 Gateway HTTPRoute로 외부 도메인에 연결됨 → 단일 GPU queue 밖의 부하. 공존 시 GPU 대기·OOM 위험, 데이터 경계가 이 플랫폼 밖.
- Ollama 이미지 `ollama/ollama:latest`, 시작 시 `ollama pull` 실행(인터넷 필요) → air-gap 불가 구성. 버전 고정(digest) + 사전 반입 모델 + pull 제거 필요. 서버 버전 0.20.7(API 응답 기준).
- Ollama env에 `OLLAMA_NUM_PARALLEL`, `OLLAMA_MAX_LOADED_MODELS`, `OLLAMA_NO_CLOUD` 미설정(기본값 사용).
- gemma4:e2b(Q4_K_M, 7.16GB, digest 7fbdbf8f5e45…)는 system prompt가 있으면 thinking으로 출력 한도를 소진 → API는 `think:false` 고정.
- Pod DNS가 nodelocaldns(hostNetwork, 169.254.25.10)라 Cilium에서는 `host` 엔티티 허용(53 포트 한정)이 필요.
- `fastapi`가 `opentelemetry-api`를 의존성으로 포함(API 패키지만, exporter/SDK 없음 → 전송 없음). 이미지 egress 차단으로 이중 보호.

### 2026-12-09 조치 (운영자 승인 후 lab에 적용)
- `default/gemma4-ollama` Service: NodePort 30947 → **ClusterIP** (외부 노드 IP 직접 호출 차단 확인. open-webui는 Service 이름 사용으로 영향 없음).
- `default/gemma4-ollama` Deployment: 시작 시 `ollama pull` 제거(args `serve`), 이미지 `ollama/ollama@sha256:487324a9…`(기존 실행 버전 0.20.7과 동일) 고정, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NO_CLOUD=1`(로그에서 인식 확인), 전략 Recreate(GPU 1장에서 RollingUpdate 교착 방지). 모델 digest 유지 확인.
- 원복: `kubectl apply -f deploy/lab/backup/ollama-*.backup.yaml` 또는 `kubectl rollout undo deploy/gemma4-ollama -n default` (백업은 Git 제외).
- 미적용(운영자 결정, 2026-12-09: lab 단독 사용 클러스터라 불필요): Ollama ingress NetworkPolicy → 클러스터 내부 임의 Pod가 Ollama에 직접 접근 가능(수용 위험). 운영 환경에서는 필수. open-webui는 계속 같은 GPU를 queue 밖에서 공유.


## 공개 도메인 노출 (2026-12-14, 운영자 결정 — 수용 위험)
- `llm.studiobasa.com`: Cloudflare 프록시(인터넷 공개). Cloudflare가 TLS를 종료하므로 **사용자 질문·답변·토큰이 외부 사업자를 평문으로 통과**한다. 프로젝트 원칙(Mode A, 원본 prompt 외부 전달 금지)과 상충하며 lab 시범 운영 한정으로 수용.
- `ai.studiobasa.com`: 내부 DNS only(Gateway 사설 IP). 이 경로는 Cloudflare를 거치지 않지만 로그인은 공개 도메인으로 이동한다.
- 완화: 관리 콘솔·Admin API·master realm은 도메인으로 라우팅하지 않음(404), Keycloak brute force 보호·비밀번호 정책, 서버측 OIDC 검증·객체 권한·RLS, 공유기 방화벽(운영자 설정).
- 운영 전 필요: Cloudflare 경유 중단(DNS only + VPN/전용선) 또는 Cloudflare Access, 속도 제한, WAF 규칙, 접속 로그 모니터링.
