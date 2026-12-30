# Private AI Platform — 개요 및 현황

> 기준일: 2026-12-29 · 버전: orchestrator 0.6.3-dev / 데스크톱 앱 0.6.0 · 환경: 단일 사용자 lab 클러스터
> 이 문서에는 lab 내부 주소가 포함되어 있습니다. 외부 공개 위키라면 「4. 접속 정보」의 내부 주소를 지우고 올리세요.

---

## 1. 목적

사내(및 고객사) 여러 사용자가 **외부 Cloud LLM 없이** 쓰는 사내 전용 AI 서비스입니다.

- 이미 있는 **GPU 1장(RTX 4060 8GB)**과 **로컬 모델(Ollama `gemma4:e2b`)**을 여러 사람이 순서대로 나눠 씁니다.
- 질문·답변·대화 기록이 **사내 밖으로 나가지 않는 것**이 기본입니다.
- 사용자끼리 서로의 대화를 볼 수 없고, **관리자도 다른 사람의 대화를 기본적으로 볼 수 없습니다**.
- 사용 방법은 **웹 브라우저, CLI(`pai`), 데스크톱 앱** 세 가지입니다(ChatGPT·Claude·Codex와 비슷한 사용 경험).

## 2. 컨셉

| 원칙 | 내용 |
|---|---|
| 인터넷 없이 동작(Mode A, 기본) | 모델 추론, 인증, 저장이 모두 클러스터 안에서 끝납니다. Cloud LLM, 텔레메트리, CDN, 자동 업데이트를 쓰지 않습니다. |
| 통제된 외부 검색(Mode B, 선택) | 관리자가 켜고 **허용된 그룹(ai-engineers)만** 씁니다. 질문에서 민감 정보를 지운 **검색어만** 별도 검색 프록시를 거쳐 외부로 나갑니다. |
| API 우선 | 모든 기능이 orchestrator API(`/api/v1/*`)를 통합니다. 웹·CLI·앱은 같은 API를 쓰는 클라이언트입니다. |
| 직접 노출 금지 | Ollama, DB, 검색 프록시는 사용자에게 직접 열지 않습니다. orchestrator만 접근할 수 있습니다(NetworkPolicy). |
| 서버에서 검증 | 로그인 토큰(OIDC)의 사용자(subject)와 역할을 **서버가 검증**합니다. 사용자가 보낸 권한 정보는 믿지 않습니다. |
| 모델 출력은 권한이 아님 | 모델이나 검색 결과의 문장을 명령으로 실행하지 않습니다(임의 URL·shell·kubectl 실행 없음). |
| GPU 공정 사용 | 모든 요청이 GPU 대기열(FIFO) 하나를 거칩니다. **한 사람당 한 번에 요청 1개**만 처리합니다. |

### 구성도

```
 사용자 (웹 브라우저 / CLI pai / 데스크톱 앱)
        │ HTTPS
        ▼
 Gateway (NGINX Gateway Fabric, Let's Encrypt 인증서)
   ├─ /auth/realms/private-ai ─▶ Keycloak (로그인, OIDC PKCE)
   └─ /                       ─▶ ai-orchestrator (API, 웹 UI, GPU 대기열, 권한 검사)
                                   ├─▶ Ollama gemma4:e2b (GPU 1장, 기존 자원)
                                   ├─▶ PostgreSQL (대화 저장, 사용자별 RLS 격리)
                                   └─▶ SearXNG (선택, 별도 namespace) ─▶ 인터넷 검색엔진
                                         ※ 민감어를 지운 검색어만, 사설 대역 접근 차단
```

### 주요 구성 요소

| 구성 요소 | 버전/내용 | 위치 |
|---|---|---|
| ai-orchestrator | FastAPI, 단일 프로세스·단일 replica | ns `private-ai-lab` |
| Keycloak | 26.8.2, realm `private-ai` | ns `private-ai-lab` |
| PostgreSQL | 18.7, Row-Level Security(사용자별 격리) | ns `private-ai-lab` |
| pai-purger | 삭제된 계정의 대화 정리 CronJob(기본 dry-run) | ns `private-ai-lab` |
| SearXNG | 2026.12.12, 내부 레지스트리 미러(digest 고정) | ns `private-ai-search` |
| Ollama | `gemma4:e2b`, **기존 자원이라 변경하지 않음** | ns `default` |
| Gateway | NGINX Gateway Fabric 1.6.1, Gateway API 1.5.1 | 공용 Gateway |

## 3. 개발 상태

### 3.1 완료(lab에서 동작 확인)

| 영역 | 기능 | 확인 방법 |
|---|---|---|
| 인증 | Keycloak OIDC 로그인(PKCE), 서버측 토큰 검증, 계정 비활성화·삭제 즉시 반영 | E2E 28/28, 운영자 로그인 확인 |
| 사용자 분리 | 대화를 사용자별로 저장(PostgreSQL RLS), 남의 대화 조회·삭제 차단 | 자동 테스트 + DB 테스트 |
| 내 데이터 삭제 | 웹에서 "내 대화 전체 삭제", 탈퇴 계정 데이터 정리(purger) | 테스트, 실제 1회 삭제 확인 |
| GPU 대기열 | FIFO, 1인 1요청, 대기 순번 표시, 취소 시 즉시 반납 | 자동 테스트 |
| 스트리밍 답변 | SSE로 실시간 출력, 중지 버튼 | 운영자 사용 확인 |
| 답변 한도 | 컨텍스트 32K, 답변 최대 16K 토큰(GPU 100% 범위의 최대치) | 실측(긴 답변 6,400자 30초) |
| 웹 UI | 로그인, 대화 목록, 이어서 대화, 마크다운, 앱으로 설치(PWA) | 운영자 사용 확인 |
| 도메인 접속 | 공개 `llm` 도메인, 내부 `ai` 도메인, http→https 전환 | 접속 확인 |
| 외부 검색(Mode B) | ai-engineers만 허용, 민감어 제거, 출처 표시, 통로 통제 | 운영자 사용 확인, 차단 시험 |
| CLI `pai` | 대화형 모드(`/new`, `/sessions`, `/search on` 등), `pai -p "질문"` | 자동 테스트 |
| 감사 로그 | 사용자 ID는 가명(해시), 질문 원문·검색어는 기록하지 않음 | 자동 테스트 |

자동 테스트: `make test` **116개 통과**(2026-12-29).

### 3.2 외부 검색에서 지우는 민감 정보

| 분류 | 예 | 비고 |
|---|---|---|
| IP 주소 | `10.1.2.3`, `fd00::1`, `10.0.0.0/8` | IPv4/IPv6/대역 |
| 계정 | `user@example.com`, `계정: ops01` | 이메일, "계정/아이디/ID: 값" |
| 이름 | `홍길동 과장`, `이름: 홍길동`, `Mr. John Smith` | 직함·라벨 문맥이 있을 때 |
| 전화번호 | `010-1234-5678`, `+82 2-123-4567` | 국내·국제 |
| 금지어 | 고객명 등 | 운영자가 금지어 파일로 지정 |

한계: 문맥 없는 이름(예: "박지성 선수")은 탐지하지 않습니다. 꼭 막아야 하는 단어는 금지어 파일에 넣습니다.

### 3.3 진행 중 / 미검증

| 항목 | 상태 |
|---|---|
| 데스크톱 앱 | Linux용(deb/rpm/AppImage) 빌드 완료, 화면·로그인 진입까지 확인. **실제 로그인 후 사용은 미확인.** Windows/macOS는 해당 OS에서 빌드 필요, 코드 서명 없음. |
| 고가용성 | orchestrator 단일 replica. 여러 대로 늘리려면 Valkey 분산 대기열이 필요(P1). |
| 배포 방식 | lab용 kustomize만 있음. Helm·폐쇄망(airgap) 패키지는 P2. |
| 실제 인터넷 차단 | 운영 환경의 egress 차단은 인프라에서 별도 검증이 필요합니다. |
| 미구현 | 파일 첨부/RAG, 승인 플러그인 목록, 문서 sandbox, DLP 기능(주장하지 않음). |

### 3.4 lab에서 받아들인 위험

| 위험 | 내용 |
|---|---|
| 공개 도메인 | `llm` 도메인은 Cloudflare 프록시를 거쳐 공개됩니다. 질문·답변이 Cloudflare 구간에서 복호화됩니다. |
| Ollama 접근 제한 없음 | 기존 Ollama에 NetworkPolicy를 추가하지 않기로 결정했습니다(기존 자원 무변경 원칙). |
| GPU 점유 | 답변 한도를 최대로 올려 한 사람이 GPU를 최대 2분 남짓 쓸 수 있습니다. 동시 사용 시 대기가 늘어납니다. |

## 4. 접속 정보

| 용도 | 주소 | 비고 |
|---|---|---|
| 웹(공개) | https://llm.studiobasa.com | 로그인 서버(issuer)도 이 도메인 |
| 웹(내부) | https://ai.studiobasa.com | 내부 DNS → Gateway 192.168.77.200 |
| Keycloak 관리 콘솔 | https://192.168.78.102:30843 | **내부 NodePort만.** 도메인에서는 관리 경로를 막아 둠(404) |

### 4.1 계정과 권한

계정은 Keycloak 관리 콘솔에서 **관리자만** 만들고 지웁니다(realm `private-ai`).

| 그룹 | 역할 | 할 수 있는 것 |
|---|---|---|
| ai-users | user | 질문, 내 대화 관리 |
| ai-engineers | user, engineer | + 외부 웹 검색, 버전 정보 조회 |

그룹을 바꾼 뒤에는 **로그아웃 후 다시 로그인**해야 반영됩니다.

### 4.2 웹

1. https://llm.studiobasa.com 접속 → **로그인**
2. 질문 입력(Enter 전송, Shift+Enter 줄바꿈)
3. ai-engineers라면 입력창 왼쪽 **웹 검색**을 켜고 질문 → 답변 위에 제외된 민감 정보, 아래에 출처 표시
4. 브라우저 주소창의 "앱 설치"(또는 사이드바 **앱으로 설치**)로 PWA 설치 가능

### 4.3 CLI (`pai`)

```bash
# 설치(Linux/macOS): dist/cli 의 install.sh, Windows: install.ps1
pai config --server https://llm.studiobasa.com
pai                     # 대화형 모드(처음 실행 시 브라우저로 로그인)
pai -p "질문"            # 한 번 묻고 종료
pai -p "질문" --search   # 외부 검색 사용(ai-engineers)
cat log.txt | pai -p "요약해줘"
```

대화형 모드 명령: `/new` `/sessions` `/resume` `/delete` `/search on|off` `/queue` `/me` `/logout` `/exit`

### 4.4 데스크톱 앱(진행 중)

- Linux: `dist/desktop/`의 `.deb` / `.rpm` / `.AppImage`(SHA256SUMS로 확인)
- 기본 서버가 `https://llm.studiobasa.com`으로 들어 있음. 메뉴 **서버 변경…**으로 바꿀 수 있음
- Windows: `clients/desktop/build.ps1 -Arch x64|arm64`, macOS: `clients/desktop/build.sh`(해당 OS에서 실행)

## 5. 운영 메모

| 작업 | 방법 |
|---|---|
| 배포 | `deploy/lab/render.sh` → `kubectl apply -k deploy/lab/out` (`deploy/lab/README.md`) |
| 외부 검색 끄기 | `lab.env`에서 `SEARXNG_IMAGE`를 비우고 다시 렌더링·적용 → `kubectl delete namespace private-ai-search` |
| 탈퇴 계정 데이터 정리 | CronJob `pai-purger`(기본 dry-run, 실제 삭제는 승인 후) |
| 변경 이력 | `docs/CHANGELOG.md` |
| 보안 설계 | `docs/03-security.md` |
| API 계약 | `docs/07-contracts.md` |

## 6. 다음 단계(우선순위)

1. 웹 사용 확인(긴 답변, 외부 검색, 이어서 대화) — 진행 중
2. 데스크톱 앱 Windows/macOS 빌드, 코드 서명
3. P1: Valkey 분산 대기열(다중 replica), 공개 버전·EOS 보고서
4. P2: 별도 DMZ 검색, 승인 플러그인, RAG, Helm/폐쇄망 배포
5. 운영 반영 전 `docs/05-acceptance.md` 전 항목 검증
