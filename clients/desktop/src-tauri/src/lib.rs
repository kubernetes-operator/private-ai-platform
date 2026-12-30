//! Private AI 데스크톱 앱.
//!
//! 설계 원칙
//! - 앱은 서버의 웹 UI(OIDC PKCE 로그인 포함)를 전용 창으로 연다. 비밀번호를 앱이 받지 않는다.
//! - Tauri IPC 명령/플러그인을 웹 페이지에 노출하지 않는다(capability 없음). 원격 페이지는 일반 브라우저 권한만 가진다.
//! - 창 이동은 설정된 서버(및 로그인 서버) origin만 허용. 그 밖의 http(s) 링크는 시스템 브라우저로 연다.
//! - 서버 설정은 로컬 설정 화면 → `https://pai-setup.invalid/save?...` 이동을 Rust가 가로채 검증·저장(IPC 대신).
//! - 텔레메트리, 자동 업데이트, 원격 스크립트 없음.

use std::{fs, path::PathBuf, sync::Mutex};

use serde::{Deserialize, Serialize};
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem, Submenu},
    webview::NewWindowResponse,
    AppHandle, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
};

const SETUP_HOST: &str = "pai-setup.invalid";
const MAIN: &str = "main";

#[derive(Default, Clone, Serialize, Deserialize, PartialEq, Debug)]
pub struct Config {
    /// 예: https://llm.example.com
    pub server: Option<String>,
    /// 로그인(Keycloak) 서버가 다른 도메인일 때만. 예: https://login.example.com
    #[serde(default)]
    pub login_server: Option<String>,
}

struct State(Mutex<Config>);

/// https://host[:port] 형식만 허용(경로·계정·쿼리 없음). 정규화된 origin 문자열 반환.
pub fn normalize_origin(raw: &str) -> Result<String, &'static str> {
    let raw = raw.trim().trim_end_matches('/');
    let raw = if raw.contains("://") { raw.to_string() } else { format!("https://{raw}") };
    let u = Url::parse(&raw).map_err(|_| "주소 형식이 올바르지 않습니다")?;
    if u.scheme() != "https" {
        return Err("https 주소만 사용할 수 있습니다");
    }
    let host = u.host_str().ok_or("호스트가 없습니다")?;
    if !u.username().is_empty() || u.password().is_some() {
        return Err("주소에 계정 정보를 넣을 수 없습니다");
    }
    if u.path() != "/" || u.query().is_some() || u.fragment().is_some() {
        return Err("서버 주소만 입력하세요(경로 없이)");
    }
    if host == SETUP_HOST {
        return Err("사용할 수 없는 주소입니다");
    }
    Ok(u.origin().ascii_serialization())
}

fn origin_of(u: &Url) -> String {
    u.origin().ascii_serialization()
}

/// 창 안에서 열어도 되는 origin인지
pub fn allowed_in_app(cfg: &Config, u: &Url) -> bool {
    let o = origin_of(u);
    [&cfg.server, &cfg.login_server].iter().any(|s| s.as_deref() == Some(o.as_str()))
}

/// 서버 웹 UI가 시작한 OIDC 요청이면 로그인 서버 origin을 돌려준다.
/// 조건: .../protocol/openid-connect/{auth,logout} 이고 redirect_uri(또는 post_logout_redirect_uri)가 설정된 서버로 돌아옴.
/// → 서버가 로그인 서버를 다른 도메인에 두어도(예: ai → llm) 앱 안에서 로그인하되, 임의 사이트는 허용하지 않는다.
pub fn oidc_login_origin(cfg: &Config, u: &Url) -> Option<String> {
    let server = cfg.server.as_deref()?;
    if u.scheme() != "https" {
        return None;
    }
    let path = u.path();
    if !(path.ends_with("/protocol/openid-connect/auth") || path.ends_with("/protocol/openid-connect/logout")) {
        return None;
    }
    let back = u
        .query_pairs()
        .find(|(k, _)| k == "redirect_uri" || k == "post_logout_redirect_uri")
        .and_then(|(_, v)| Url::parse(&v).ok())?;
    (origin_of(&back) == server).then(|| origin_of(u))
}

/// 앱 번들 로컬 화면(설정 페이지)인지: macOS/Linux tauri://localhost, Windows http(s)://tauri.localhost
pub fn is_local(u: &Url) -> bool {
    matches!(u.scheme(), "tauri") || u.host_str() == Some("tauri.localhost")
}

fn config_path(app: &AppHandle) -> Option<PathBuf> {
    app.path().app_config_dir().ok().map(|d| d.join("config.json"))
}

fn load_config(app: &AppHandle) -> Config {
    let mut cfg: Config = config_path(app)
        .and_then(|p| fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    // 잘못 편집된 설정은 무시(설정 화면으로)
    cfg.server = cfg.server.and_then(|s| normalize_origin(&s).ok());
    cfg.login_server = cfg.login_server.and_then(|s| normalize_origin(&s).ok());
    if cfg.server.is_none() {
        // 배포판 기본 서버(빌드 시 PAI_DEFAULT_SERVER), 없으면 설정 화면
        cfg.server = option_env!("PAI_DEFAULT_SERVER").and_then(|s| normalize_origin(s).ok());
    }
    cfg
}

fn save_config(app: &AppHandle, cfg: &Config) -> Result<(), String> {
    let p = config_path(app).ok_or("설정 경로를 찾을 수 없습니다")?;
    if let Some(d) = p.parent() {
        fs::create_dir_all(d).map_err(|e| e.to_string())?;
    }
    fs::write(&p, serde_json::to_vec_pretty(cfg).map_err(|e| e.to_string())?).map_err(|e| e.to_string())
}

fn setup_url(error: Option<&str>, cfg: &Config) -> WebviewUrl {
    let mut q = url::form_urlencoded::Serializer::new(String::new());
    if let Some(s) = &cfg.server {
        q.append_pair("server", s);
    }
    if let Some(s) = &cfg.login_server {
        q.append_pair("login", s);
    }
    if let Some(e) = error {
        q.append_pair("error", e);
    }
    WebviewUrl::App(format!("index.html#{}", q.finish()).into())
}

fn navigate(win: &WebviewWindow, target: WebviewUrl) {
    let url = match target {
        WebviewUrl::External(u) => u,
        WebviewUrl::App(p) => {
            let base = win.url().ok().filter(is_local).unwrap_or_else(|| {
                Url::parse(if cfg!(windows) { "http://tauri.localhost/" } else { "tauri://localhost/" }).unwrap()
            });
            let s = p.to_string_lossy().to_string();
            base.join(&s).unwrap_or(base)
        }
        _ => return,
    };
    let _ = win.navigate(url);
}

/// 설정 화면 제출 처리: https://pai-setup.invalid/save?server=...&login=...
fn handle_setup(app: &AppHandle, u: &Url) {
    let Some(win) = app.get_webview_window(MAIN) else { return };
    let mut server = None;
    let mut login = None;
    for (k, v) in u.query_pairs() {
        match k.as_ref() {
            "server" => server = Some(v.to_string()),
            "login" if !v.trim().is_empty() => login = Some(v.to_string()),
            _ => {}
        }
    }
    let result = (|| -> Result<Config, String> {
        let server = normalize_origin(server.as_deref().unwrap_or("")).map_err(str::to_string)?;
        let login_server = login.map(|l| normalize_origin(&l).map_err(|e| format!("로그인 서버: {e}"))).transpose()?;
        Ok(Config { server: Some(server), login_server })
    })();
    match result {
        Ok(cfg) => {
            if let Err(e) = save_config(app, &cfg) {
                navigate(&win, setup_url(Some(&format!("저장 실패: {e}")), &cfg));
                return;
            }
            let target = Url::parse(cfg.server.as_deref().unwrap()).unwrap();
            *app.state::<State>().0.lock().unwrap() = cfg;
            navigate(&win, WebviewUrl::External(target));
        }
        Err(e) => {
            let cur = app.state::<State>().0.lock().unwrap().clone();
            navigate(&win, setup_url(Some(&e), &cur));
        }
    }
}

fn open_external(u: &Url) {
    if matches!(u.scheme(), "http" | "https") {
        let _ = tauri_plugin_opener::open_url(u.as_str(), None::<&str>);
    }
}

fn build_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let server = MenuItem::with_id(app, "server", "서버 변경…", true, None::<&str>)?;
    let reload = MenuItem::with_id(app, "reload", "새로 고침", true, Some("CmdOrCtrl+R"))?;
    let home = MenuItem::with_id(app, "home", "처음 화면", true, None::<&str>)?;
    // PredefinedMenuItem::quit은 Linux 미지원 → 직접 처리
    let quit = MenuItem::with_id(app, "quit", "종료", true, Some("CmdOrCtrl+Q"))?;
    let app_menu = Submenu::with_items(
        app,
        "Private AI",
        true,
        &[&home, &reload, &server, &PredefinedMenuItem::separator(app)?, &quit],
    )?;
    let edit = Submenu::with_items(
        app,
        "편집",
        true,
        &[
            &PredefinedMenuItem::undo(app, None)?,
            &PredefinedMenuItem::redo(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, None)?,
            &PredefinedMenuItem::copy(app, None)?,
            &PredefinedMenuItem::paste(app, None)?,
            &PredefinedMenuItem::select_all(app, None)?,
        ],
    )?;
    Menu::with_items(app, &[&app_menu, &edit])
}

pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let handle = app.handle().clone();
            let cfg = load_config(&handle);
            let start = match &cfg.server {
                Some(s) => WebviewUrl::External(Url::parse(s)?),
                None => setup_url(None, &cfg),
            };
            app.manage(State(Mutex::new(cfg)));
            app.set_menu(build_menu(&handle)?)?;

            let nav_app = handle.clone();
            let win_app = handle.clone();
            WebviewWindowBuilder::new(app, MAIN, start)
                .title("Private AI")
                .inner_size(1100.0, 780.0)
                .min_inner_size(420.0, 500.0)
                .disable_drag_drop_handler()
                .on_navigation(move |u| {
                    if u.host_str() == Some(SETUP_HOST) {
                        let (a, u) = (nav_app.clone(), u.clone());
                        // 탐색 콜백 안에서 다시 navigate하지 않도록 메인 스레드로 넘긴다
                        let _ = nav_app.run_on_main_thread(move || handle_setup(&a, &u));
                        return false;
                    }
                    if is_local(u) || matches!(u.scheme(), "about" | "data" | "blob") {
                        return u.scheme() != "data"; // data: 최상위 이동 금지
                    }
                    let state = nav_app.state::<State>();
                    let mut cfg = state.0.lock().unwrap();
                    if allowed_in_app(&cfg, u) {
                        return true;
                    }
                    if let Some(login) = oidc_login_origin(&cfg, u) {
                        cfg.login_server = Some(login); // 이번 실행 동안 로그인 서버로 기억(저장하지 않음)
                        return true;
                    }
                    drop(cfg);
                    open_external(u); // 출처 링크 등 외부 사이트 → 시스템 브라우저
                    false
                })
                .on_new_window(move |u, _features| {
                    let cfg = win_app.state::<State>().0.lock().unwrap().clone();
                    if allowed_in_app(&cfg, &u) {
                        if let Some(w) = win_app.get_webview_window(MAIN) {
                            let _ = w.navigate(u);
                        }
                    } else {
                        open_external(&u);
                    }
                    NewWindowResponse::Deny
                })
                .build()?;
            Ok(())
        })
        .on_menu_event(|app, ev| {
            let Some(win) = app.get_webview_window(MAIN) else { return };
            let cfg = app.state::<State>().0.lock().unwrap().clone();
            match ev.id().as_ref() {
                "server" => navigate(&win, setup_url(None, &cfg)),
                "quit" => app.exit(0),
                "reload" => {
                    let _ = win.reload();
                }
                "home" => match cfg.server.as_deref().map(Url::parse) {
                    Some(Ok(u)) => navigate(&win, WebviewUrl::External(u)),
                    _ => navigate(&win, setup_url(None, &cfg)),
                },
                _ => {}
            }
        })
        .run(tauri::generate_context!())
        .expect("Private AI 앱을 시작하지 못했습니다");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn origin_rules() {
        assert_eq!(normalize_origin("llm.example.com").unwrap(), "https://llm.example.com");
        assert_eq!(normalize_origin(" https://llm.example.com/ ").unwrap(), "https://llm.example.com");
        assert_eq!(normalize_origin("https://h.example:8443").unwrap(), "https://h.example:8443");
        for bad in [
            "http://llm.example.com",
            "https://u:p@llm.example.com",
            "https://llm.example.com/x",
            "https://llm.example.com/?a=1",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://pai-setup.invalid",
            "",
        ] {
            assert!(normalize_origin(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn navigation_allowlist() {
        let cfg = Config { server: Some("https://ai.example.com".into()), login_server: Some("https://llm.example.com".into()) };
        let ok = |s: &str| allowed_in_app(&cfg, &Url::parse(s).unwrap());
        assert!(ok("https://ai.example.com/static/app.js"));
        assert!(ok("https://llm.example.com/auth/realms/private-ai/protocol/openid-connect/auth?x=1"));
        assert!(!ok("http://ai.example.com/")); // 다운그레이드 금지
        assert!(!ok("https://ai.example.com.evil.example/"));
        assert!(!ok("https://kubernetes.io/releases/"));
        assert!(!allowed_in_app(&Config::default(), &Url::parse("https://ai.example.com/").unwrap()));
        assert!(is_local(&Url::parse("tauri://localhost/index.html").unwrap()));
        assert!(is_local(&Url::parse("http://tauri.localhost/index.html").unwrap()));
        assert!(!is_local(&Url::parse("https://tauri.localhost.evil.example/").unwrap()));
    }

    #[test]
    fn oidc_login_server_learned_only_for_own_redirect() {
        let cfg = Config { server: Some("https://ai.example.com".into()), login_server: None };
        let f = |s: &str| oidc_login_origin(&cfg, &Url::parse(s).unwrap());
        assert_eq!(
            f("https://llm.example.com/auth/realms/r/protocol/openid-connect/auth?client_id=w&redirect_uri=https%3A%2F%2Fai.example.com%2F"),
            Some("https://llm.example.com".into())
        );
        assert_eq!(
            f("https://llm.example.com/auth/realms/r/protocol/openid-connect/logout?post_logout_redirect_uri=https%3A%2F%2Fai.example.com%2F"),
            Some("https://llm.example.com".into())
        );
        // 다른 곳으로 돌아가는 요청, OIDC가 아닌 경로, http는 거부
        assert_eq!(f("https://evil.example/x/protocol/openid-connect/auth?redirect_uri=https%3A%2F%2Fevil.example%2F"), None);
        assert_eq!(f("https://evil.example/page?redirect_uri=https%3A%2F%2Fai.example.com%2F"), None);
        assert_eq!(f("http://llm.example.com/auth/realms/r/protocol/openid-connect/auth?redirect_uri=https%3A%2F%2Fai.example.com%2F"), None);
        assert_eq!(f("https://llm.example.com/auth/realms/r/protocol/openid-connect/auth?redirect_uri=https%3A%2F%2Fai.example.com.evil.example%2F"), None);
    }
}
