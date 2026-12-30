"""pai CLI: 설정, 대화형 모드 흐름(네트워크 없이 api/stream 대체)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/cli"))
import pai  # noqa: E402


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(pai, "CONFIG_FILE", tmp_path / "config.json")
    for k in ("AI_API_URL", "AI_OIDC_ISSUER", "AI_CA_FILE"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def test_configure_single_domain(cfg):
    d = pai.configure("https://llm.example.internal/")
    assert d == {"api_url": "https://llm.example.internal",
                 "oidc_issuer": "https://llm.example.internal/auth/realms/private-ai"}
    assert pai.https_url("AI_OIDC_ISSUER") == "https://llm.example.internal/auth/realms/private-ai"
    for bad in ("http://llm.example.internal", "https://u:p@llm.example.internal", "https://h/x?y=1"):
        with pytest.raises(SystemExit):
            pai.configure(bad)


def test_env_overrides_config(cfg, monkeypatch):
    pai.configure("https://llm.example.internal")
    monkeypatch.setenv("AI_API_URL", "https://other.example.internal")
    assert pai.https_url("AI_API_URL") == "https://other.example.internal"


def test_repl_flow(cfg, monkeypatch, capsys):
    calls, streamed = [], []
    inputs = iter(["안녕", "/sessions", "이어서 질문", "/new", "새 질문", "x" * 4001, "/unknown", "/exit"])

    def api(method, path, data=None):
        calls.append((method, path))
        if path == "/api/v1/me":
            return {"sub": "s", "roles": ["user"]}
        if path == "/api/v1/plugins":
            return {"external_search": False}
        if method == "POST" and path == "/api/v1/sessions":
            return {"id": f"sid-{len([c for c in calls if c == ('POST', '/api/v1/sessions')])}"}
        if path == "/api/v1/sessions":
            return {"sessions": [{"id": "sid-1", "title": "안녕", "message_count": 2}]}
        raise AssertionError(path)

    monkeypatch.setattr(pai, "access_token", lambda: "t")
    monkeypatch.setattr(pai, "https_url", lambda n: "https://llm.example.internal")
    monkeypatch.setattr(pai, "api", api)
    monkeypatch.setattr(pai, "stream", lambda q, sid, quiet=False, search=False: streamed.append((q, sid)))
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    pai.repl()
    # 첫 질문에서 session 생성, 같은 대화는 같은 session, /new 후 새 session
    assert streamed == [("안녕", "sid-1"), ("이어서 질문", "sid-1"), ("새 질문", "sid-2")]
    err = capsys.readouterr()
    assert "* sid-1" in err.out and "너무 깁니다" in err.err and "알 수 없는 명령" in err.out


def test_multiline_input(monkeypatch):
    lines = iter(["첫 줄\\", "둘째 줄"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    assert pai.read_input() == "첫 줄\n둘째 줄"


def test_repl_api_error_does_not_exit(cfg, monkeypatch, capsys):
    inputs = iter(["질문", "/exit"])
    monkeypatch.setattr(pai, "access_token", lambda: "t")
    monkeypatch.setattr(pai, "https_url", lambda n: "https://h")
    monkeypatch.setattr(pai, "api", lambda m, p, d=None: {"sub": "s", "roles": []} if p == "/api/v1/me" else {"id": "s1"})

    def boom(q, sid, quiet=False, search=False):
        raise pai.ApiError("error 503: busy")

    monkeypatch.setattr(pai, "stream", boom)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    pai.repl()
    assert "error 503" in capsys.readouterr().err


def test_repl_search_toggle(cfg, monkeypatch, capsys):
    got = []
    inputs = iter(["/search on", "질문", "/search off", "질문2", "/exit"])
    monkeypatch.setattr(pai, "access_token", lambda: "t")
    monkeypatch.setattr(pai, "https_url", lambda n: "https://h")
    monkeypatch.setattr(pai, "api", lambda m, p, d=None: {"sub": "s", "roles": ["engineer"]} if p == "/api/v1/me"
                        else {"external_search": True} if p == "/api/v1/plugins" else {"id": "s1"})
    monkeypatch.setattr(pai, "stream", lambda q, sid, quiet=False, search=False: got.append((q, search)))
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    pai.repl()
    assert got == [("질문", True), ("질문2", False)]
