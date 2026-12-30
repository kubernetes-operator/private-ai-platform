"""웹 화면: 정적 파일 제공, CSP 분리, 공개 설정, 웹 client(azp) 허용 범위, 외부 리소스/innerHTML 미사용."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "services/orchestrator/private_ai/web"


def test_index_and_assets_served_with_web_csp(fresh, idp):
    r = fresh.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp and "'unsafe-eval'" not in csp
    assert "connect-src 'self' https://id.test.invalid" in csp and "frame-ancestors 'none'" in csp
    for path, ctype in [("/static/app.js", "javascript"), ("/static/app.css", "css"), ("/sw.js", "javascript"),
                        ("/manifest.webmanifest", "manifest+json"), ("/static/icon-192.png", "png")]:
        a = fresh.get(path)
        assert a.status_code == 200 and ctype in a.headers["content-type"], path
    assert fresh.get("/static/../main.py").status_code == 404


def test_api_keeps_strict_csp(fresh):
    assert fresh.get("/healthz").headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"


def test_web_config_public_only(fresh, idp, monkeypatch):
    monkeypatch.setenv("AI_WEB_CLIENT_ID", "private-ai-web")
    assert fresh.get("/web-config.json").json() == {"issuer": "https://id.test.invalid/realms/private-ai",
                                                    "client_id": "private-ai-web"}


def test_web_client_azp_allowlist(fresh, idp, monkeypatch):
    web = idp("user-a", azp="private-ai-web")
    assert fresh.get("/api/v1/me", headers=web).status_code == 401  # 기본값은 desktop만
    monkeypatch.setenv("OIDC_CLIENT_ID", "private-ai-desktop,private-ai-web")
    assert fresh.get("/api/v1/me", headers=web).status_code == 200
    assert fresh.get("/api/v1/me", headers=idp("user-a")).status_code == 200
    assert fresh.get("/api/v1/me", headers=idp("user-a", azp="private-ai-purger")).status_code == 401


def test_web_files_have_no_external_resources_or_innerhtml():
    for f in WEB.rglob("*"):
        if f.suffix in (".html", ".js", ".css", ".webmanifest"):
            text = f.read_text()
            assert not re.search(r"https?://", text), f"external URL in {f.name}"
            assert "innerHTML" not in text.replace("innerHTML 미사용", ""), f"innerHTML in {f.name}"
            assert "eval(" not in text and "localStorage" not in text, f.name
