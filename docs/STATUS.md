# STATUS — private-ai-platform
갱신: 2026-12-30 · 역할: integrator · 브랜치: feature/standardize-2026-12 (기준: feature/baseline-import)

## 현재
- 기존 소스 전체를 `feature/baseline-import`(6af3be9)로 가져옴 — v0.7-dev(데스크톱 앱 Tauri, 2026-12-20)·v0.6.3-dev(1인 답변 한도 32K 컨텍스트, lab 배포)까지. main에는 first commit만 있다.
- lab 배포는 Kustomize(`deploy/lab`). 인증은 Keycloak OIDC 전용, Mode B 검색(SearXNG)은 engineer 역할만.

## 다음
- [ ] `feature/baseline-import` → main 머지(사용자 승인 필요), 이후 이 정규화 브랜치 머지
- [ ] Kustomize → Helm 전환: `deploy/helm/private-ai-platform`(values.yaml·values-lab.yaml, sha 이미지 태그), 기존 lab 렌더와 동등성 검사 — hub check 오류
- [ ] README 미구현 목록 최신화(현재 "v0.4-dev" 표기, 웹 검색·Tauri Desktop은 v0.6/v0.7에서 구현됨)
- [ ] hub check 비밀값 오탐 처리: `clients/desktop/src-tauri/src/lib.rs` 테스트의 거부용 예시 URL(example.com, userinfo 포함)이 `url_userpass` 패턴에 걸림 — 예시 문자열 변경 또는 hub 예외 여부 결정
- [ ] IdP 전용 원칙·오프라인 기본값 보존 상태에서 검색 차단·세션 격리·PWA 셸 검증
- [ ] 남은 위험 해소(CHANGELOG 기준): 프로세스 내 queue로 1 replica 필수(Valkey 분산 queue), DB 백업/HA/암호화 없음(lab), Gateway↔Pod 구간 평문, `AI_AUDIT_SALT` 고정 필요(운영자), Ollama ingress 미제한(수용 위험)·open-webui가 queue 밖에서 GPU 공유
- [ ] 미검증 항목: 데스크톱 실제 로그인 후 대화·Windows/macOS 빌드·코드 서명, 브라우저 PWA 설치·도메인 E2E·Cloudflare 경유 SSE, ai-engineers 계정 검색 토글, MFA/복구 절차
- [ ] 승인된 Gitea에 배포 원본 미러, deploy/argocd 연결(Helm 전환 후)
- [ ] web-standard 적용 범위 결정(IdP 전용이므로 로컬 계정 기능 제외, 메뉴·테마만 해당 여부)

## 막힘
- 원래 Git 이력 위치 불명 — 현재는 작업트리 스냅샷으로 가져옴(feature/baseline-import)
- `feature/baseline-import` main 머지는 사용자 승인 대기(미병합 브랜치)

## 최근 검증
- 2026-12-30 `make test`(워크트리, /ai/private-ai-platform/.venv 사용) → PASS 116 passed
- 2026-12-30 `/ai/scripts/hub check private-ai-platform --at <worktree>` → 문서 오류 0, 남은 오류 2(Helm 차트 없음, 비밀값 패턴 오탐 1건 — 이번 범위 아님)
- 2026-12-21 lab orchestrator 긴 답변 스트리밍 6,400자 30.7초 `stop`, readyz OK (docs/CHANGELOG.md v0.6.3-dev)

## 참고
- 변경 이력: [CHANGELOG.md](CHANGELOG.md) · 시험 결과: [TEST_RESULTS.md](TEST_RESULTS.md) · 로드맵: [06-roadmap.md](06-roadmap.md) · 인수 기준: [05-acceptance.md](05-acceptance.md)
