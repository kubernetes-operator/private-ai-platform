# 계정 관리 (Keycloak)
1. 승인된 내부 Keycloak 및 PostgreSQL 설치 후 TLS 및 내부 CA 구성. 운영 Keycloak은 dev 모드 금지. admin console은 관리 네트워크로 제한. 초기 bootstrap 관리자 비밀번호는 Secret으로 설정; Git에 기록 금지.
2. Admin Console에서 Create realm → `identity/private-ai-realm.json` import. 기존 realm 덮어쓰기 금지. issuer와 JWKS는 실제 내부 URL을 API에 설정. 실제 버전에 따라 import 설정 검증.
3. Users → Add user → Username/Enabled 입력. Credentials → Set password → Temporary ON. Groups에서 ai-users(일반) 또는 ai-engineers(엔지니어) 추가. 등록은 관리자만 가능, self-registration 금지.
4. 권한 변경: Groups/Role mapping에서 대상 역할 추가/제거. Security Admin, System Admin 역할은 별도 승인으로 직접 할당. 이 앱 역할은 Keycloak 관리자 권한과 다름. Keycloak realm 관리 권한은 별도 최소 권한 관리자에게 부여.
5. 비활성화: Users → 대상 → Enabled OFF, Sessions에서 logout. `OIDC_USERINFO_URL`을 설정하면 API가 사용자 본인 토큰으로 userinfo를 확인해 비활성/로그아웃을 최대 `AI_REVOCATION_CACHE_SECONDS`(기본 30초) 내 차단한다(앱에 IdP 관리자 권한 불필요, IdP 장애 시 503 fail-closed). 미설정 시 access token 수명(300초)까지 유효. 계정 삭제는 보존 정책 승인 후 수행.
6. 초기 비밀번호 변경 및 MFA(WebAuthn/TOTP), 사내 SMTP 없이 복구 절차를 운영자가 구성. 사용자 계정 생성/수정/비활성화 이벤트 감사 활성화 및 보호.
7. OIDC client `private-ai-desktop`은 public + authorization code PKCE S256, redirect `http://127.0.0.1:18765/callback` (loopback only). 실제 앱 로그인 미구현. 테스트는 승인된 OIDC 클라이언트로 토큰 발급. direct access grant/implicit flow 금지. audience `private-ai-api`, azp `private-ai-desktop`, realm_access.roles, typ Bearer 확인.
7-1. Keycloak 25+ 주의: client의 default scope에 `basic`이 없으면 access token에 `sub`가 없어 API가 모든 토큰을 거부한다. realm 파일에 `basic`, `acr`, `roles`, `profile`을 지정했다. 로그인 시 `scope=openid` 필요(userinfo).
7-2. realm 설정: 비밀번호 정책 length(12)/notUsername/passwordHistory(3), brute force 5회, 로그인·관리 이벤트 기록(관리 이벤트 상세 본문 제외).
7-3. Lab 자동 검증: `scripts/lab/keycloak_lifecycle_test.py` (deploy/lab/README.md).
8. 자체 사용자 관리 UI는 v0.4 후보. 최초에는 Keycloak 콘솔을 사용하여 별도 관리자 비밀/API 권한을 Orchestrator에 주지 않는다.

| 역할 | 기능 |
|---|---|
| user | 개인 대화 |
| engineer | 대화 + 공개 버전 조회 |
| security-admin | 대화 + 공개 버전 조회, 향후 보안 정책 승인 |
| system-admin | 대화 + 공개 버전 조회, 향후 시스템 관리 |
현재 별도 관리 API 없음. 대화는 비영속 in-memory session(owner 격리, docs/08). 모든 역할에 타 사용자 데이터 접근 권한 없음.
공식 문서: https://www.keycloak.org/docs/latest/server_admin/index.html
