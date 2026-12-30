# private-ai-platform — 에이전트 규칙

공통 규칙은 `/ai/AGENTS.md`(= `/ai/CLAUDE.md`)를 따른다. 이 파일에는 이 프로젝트에만 해당하는 내용만 적는다.

- 소유/프로필: company / k8s-app
- 목적: 사내/고객사 다중 사용자 Private AI Platform. 기존 Ollama `gemma4:e2b`, RTX 4060 8GB 한 장 공유. Kubernetes 기반 API-first, Windows ARM64/AMD64, macOS arm64, Linux desktop. RTX 2070 비교 제외.

## 불변조건 (절대 규칙)
- 인터넷 연결 없는 Mode A가 기본. Mode B(통제된 외부 검색)는 관리자 정책으로만 활성화. 임의 Cloud LLM/telemetry/CDN/업데이트/외부 MCP 금지.
- 원본 prompt, 고객명, 내부 IP, 파일, 세션, 토큰, 로그를 외부 도구에 전달하지 말 것. 실제 데이터 대신 synthetic fixture만 Claude/Codex에 사용.
- Ollama, 검색, 플러그인, DB는 사용자에게 직접 노출 금지. 모델 출력은 권한/명령으로 간주하지 말 것. 임의 URL, shell, kubectl, SSH 실행 금지.
- OIDC subject를 서버에서 검증. 사용자별 데이터 분리 및 모든 object-level 권한 검사. 권한/보안 등급은 사용자 입력을 신뢰하지 않는다. 계정 생성/삭제는 IdP 관리자 전용(앱에 로컬 계정을 만들지 않는다). 관리자라도 타 사용자 대화 기본 열람 금지.
- 외부 문서, plugin 결과는 비신뢰 데이터. 버전/EOS/CVE는 공식 자료 확인 후 표시하며 LLM 생성 숫자를 사실로 채택하지 않는다.

## 작업 범위와 금지 (승인 필요)
- 기존 클러스터, GPU, Registry, Repository를 임의 변경하지 않는다. real kubectl apply, helm install, 방화벽 변경, 인터넷 활성화, 실제 계정 변경은 명시 승인 전 금지.
- 기존 Ollama를 변경/재배포하지 않는다.
- 비밀값을 Git/로그/테스트/답변에 기록하지 않는다. 테스트는 mock으로 실행. 패키지 설치/외부 다운로드 전 승인.
- 한국어 문서, 간결한 Draw.io 스타일, 색상 최소화. 기존 프로젝트 경로 변경 금지.

## 작업 절차
1. README, docs/01~06, docs/07-contracts.md, 현재 테스트 및 git 상태 검토.
2. `make test`를 실행(의존성 준비된 경우). 실패 원인과 제약을 먼저 기록.
3. Phase 순서로 진행(`docs/06-roadmap.md`). 작은 단위로 구현하고 테스트한다. 새 기능마다 권한/격리/실패 테스트 포함.
4. 각 작업 종료 시 변경 파일, 실행 결과, 남은 위험, 배포 방법을 `docs/CHANGELOG.md`에 기록하고 `docs/STATUS.md`를 갱신.
5. 테스트하지 않은 기능을 완료로 표기하지 않는다. 배포 전에 `docs/05-acceptance.md` 전 항목 검증.

## 우선순위
- P0: 계정 수명주기/인증, 사용자 분리, 단일 GPU queue, API/stream, offline 검색.
- P1: PostgreSQL RLS, Valkey 분산 queue, Tauri OIDC PKCE, 공개 버전 보고서.
- P2: 별도 DMZ 검색, 승인 plugin registry, RAG, 문서 sandbox, Helm/airgap 배포.

## 이력 (초기 스타터 제약, 현재는 docs/STATUS.md·docs/CHANGELOG.md로 대체)
- (초기) API는 비영속 단일 프로세스, 단일 replica/worker만 지원. 사용자 history 저장 미구현. Keycloak 실제 통합/desktop 및 Kubernetes 배포 미검증.
  → v0.2~v0.7-dev에서 PostgreSQL RLS 세션 저장, Keycloak lab 통합, lab 배포(`deploy/lab`), 데스크톱 소스(Tauri)가 추가됨. 단일 replica 제약(프로세스 내 queue)은 Valkey 분산 queue 전까지 여전히 유효.
- 여전히 유효: No DLP claims. 모델 직접 API 비노출과 실제 egress 차단은 인프라에서 검증 필요.

## 구조와 명령
- 검증: `make test` (mock), `make test-pg`(로컬 postgres 이미지 있을 때), `make test-live`(opt-in, 합성 prompt)
- 배포: 현재 Kustomize(`deploy/kubernetes/base`, lab은 `deploy/lab`). 목표는 Helm `deploy/helm/private-ai-platform`.
