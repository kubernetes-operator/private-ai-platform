# Private AI 데스크톱 앱 (Tauri 2)

서버의 웹 UI를 전용 앱 창으로 엽니다(ChatGPT 데스크톱 앱과 같은 사용 방식). 로그인은 서버의 OIDC(PKCE)이며 앱은 비밀번호를 받거나 저장하지 않습니다.

## 보안 설계
- 웹 페이지에 Tauri IPC/플러그인 노출 없음(capability 비어 있음). 원격 페이지는 일반 브라우저 권한만 가짐.
- 창 안 이동 허용: 설정된 서버 origin, 그리고 서버가 시작한 OIDC 요청(redirect_uri가 서버로 돌아오는 경우)의 로그인 서버 origin. 그 밖의 http(s) 링크(검색 출처 등)는 시스템 브라우저로 열고, 새 창은 만들지 않음.
- https만 허용, 주소에 계정·경로 불가. 텔레메트리·자동 업데이트·원격 스크립트 없음.
- 서버 설정: 로컬 설정 화면 → `https://pai-setup.invalid/save` 이동을 앱(Rust)이 가로채 검증·저장(IPC 미사용).
- 토큰: 웹 UI와 같이 메모리에만 보관. 앱을 다시 열면 Keycloak 세션이 유효한 동안 로그인 버튼만 누르면 됨.

## 빌드
| OS | 명령 | 결과 |
|---|---|---|
| Linux x64 | `PAI_DEFAULT_SERVER=https://<서버> ./build.sh` | `.deb`, `.rpm`, `.AppImage` |
| macOS arm64 | `PAI_DEFAULT_SERVER=https://<서버> ./build.sh` (Xcode CLT, Rust, Node 22) | `.dmg` |
| Windows x64/ARM64 | `$env:PAI_DEFAULT_SERVER="https://<서버>"; .\build.ps1 -Arch x64` (또는 `arm64`) | NSIS `.exe`(+x64 `.msi`) |

결과는 `dist/desktop/`과 `SHA256SUMS`. `PAI_DEFAULT_SERVER` 없이 빌드하면 첫 실행 때 서버 주소를 입력받습니다.
미서명 빌드이므로 Windows SmartScreen / macOS Gatekeeper 경고가 납니다(사내 코드 서명 인증서로 서명 필요).

## 설정 파일
- Linux `~/.config/kr.local.privateai.desktop/config.json`, macOS `~/Library/Application Support/kr.local.privateai.desktop/config.json`, Windows `%APPDATA%\kr.local.privateai.desktop\config.json`
- 메뉴: 처음 화면 / 새로 고침(Ctrl+R) / 서버 변경… / 종료(Ctrl+Q)

`src/App.tsx`는 이전 스캐폴드(미사용)입니다.
