# Private AI Platform — v0.4-dev
Air-gap 우선, 다중 사용자, RTX 4060 8GB 단일 Gemma 4 공유.
이 패키지는 완성 제품이 아닌 실행 가능한 API 코어와 개발 계약/배포 골격이다.

## 상태
- 구현: OIDC JWT 검증 + userinfo 기반 계정 폐기 반영, 역할 검증, 단일 GPU FIFO queue(대기/추론 timeout, 연결 종료·job 취소), Ollama chat + SSE 스트리밍(think off), 사용자별 session(in-memory 또는 PostgreSQL RLS)/job(owner 격리), 메타데이터 감사 로그, 보안 헤더/본문 제한, 공개 스냅샷(서명·스키마·anti-rollback), air-gap 번들 서명/검증, 오프라인 이미지 빌드, CLI PKCE 로그인, lab 배포(`deploy/lab`).
- 데이터 삭제: 셀프 삭제 API, 삭제 계정 정리 CronJob(dry-run 기본).
- 미구현: 첨부, 실제 웹 검색, MCP, DLP, 관리자 자체 UI, 분산 Queue, Helm, Tauri Desktop.
- 결과/한계: `docs/CHANGELOG.md`, `docs/TEST_RESULTS.md`, `docs/05-acceptance.md`. Lab 테스트 절차: `deploy/lab/README.md`.
- Keycloak Admin Console에서 사용자 생성/비활성화/역할 지정 가능(실제 IdP 설치 및 realm import 필요). 앱은 관리자 API 권한을 갖지 않는다.
- 기존 Ollama를 변경/재배포하지 않는다. 사내 Git/Claude Code 등 외부 AI에 실제 고객 데이터, 토큰, 운영 로그를 넣지 않는다.

## 시작
```bash
cd /ai/private-ai-platform
bash scripts/bootstrap-dev.sh
source .venv/bin/activate
cp .env.example .env
# .env를 내부 IdP 및 Ollama에 맞춰 수정 (파일 권한 600)
chmod 600 .env
set -a; source .env; set +a
make test                 # unit/보안/스트리밍 테스트(mock) + PostgreSQL RLS(로컬 postgres:18.7 이미지 있을 때)
# AI_LIVE_OLLAMA_URL=http://<ollama>:11434 make test-live   # 실제 Ollama, 합성 prompt
make run
```
`bootstrap-dev.sh`는 기본적으로 로컬 wheelhouse만 사용한다. 인터넷이 허용된 개발 영역에서만 `ALLOW_ONLINE_DEPS=1 bash scripts/bootstrap-dev.sh` 사용. 의존성 후보는 초기 버전 범위이며 배포 전 lock/hashes/SBOM 및 취약점 검증 필수.

## 계정 생성
`docs/01-accounts.md`: 내부 Keycloak에서 `identity/private-ai-realm.json` import 후 관리자 콘솔 Users에서 생성, `ai-users` 그룹 지정, 임시 비밀번호 발급. 관리자 계정은 별도로 관리.

## 호출
`AI_ACCESS_TOKEN`에는 OIDC Authorization Code + PKCE로 발급된 access token만 입력한다. 비밀번호 방식의 토큰 발급은 지원하지 않는다.
```bash
export AI_API_URL=https://ai.local.cloud
# AI_ACCESS_TOKEN은 승인된 OIDC 클라이언트에서 발급 후 안전하게 설정
python clients/cli/pai.py login   # PKCE (AI_OIDC_ISSUER, AI_CA_FILE 필요)
python clients/cli/pai.py ask 'Kubernetes와 Kubespray의 차이를 설명해줘'
```

## Claude Code
```bash
cd /ai/private-ai-platform
claude
```
`CLAUDE.md`(→ `AGENTS.md`) 자동 로딩을 확인하고 `prompts/START_HERE.md`를 전달한다. 기능별 완료 기준은 `docs/06-roadmap.md`.

## 배포
`deploy/kubernetes/base`는 fail-closed 배포 골격이다. 이미지, TLS, DNS, 실제 Ollama/IdP 및 Gateway 경로를 검증하기 전 적용하지 않는다. `docs/04-deployment.md` 참고. 완전 폐쇄망에서 인터넷 연결 없이 운영해야 한다. `deploy/airgap/README.md` 참고.

## 개발 규칙
- 프로젝트 규칙: [AGENTS.md](AGENTS.md)
- 현재 상태·다음 작업: [docs/STATUS.md](docs/STATUS.md)
- /ai 공통 규칙: `/ai/CLAUDE.md`
