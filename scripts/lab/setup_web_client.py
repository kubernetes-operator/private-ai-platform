#!/usr/bin/env python3
"""LAB ONLY: 웹/PWA 로그인용 Keycloak 공개 client `private-ai-web` 생성/갱신 — 운영자가 실행(재실행 안전).

- public client(비밀값 없음), Authorization Code + PKCE S256만, password/implicit/service account 끔
- redirect/로그아웃 URI는 WEB_ORIGINS의 각 origin + "/" 로 정확히 한정(와일드카드 없음), CORS webOrigins도 동일
- access token audience: private-ai-api (desktop client와 동일 mapper), 기본 scope basic/acr/roles/profile
관리자 자격은 Secret keycloak-bootstrap-admin에서 메모리로만 읽고 출력하지 않는다.

사용:
  KC_URL=https://<keycloak> AI_CA_FILE=deploy/lab/out/lab-ca.crt \
  WEB_ORIGINS=https://<lab-host>:30844,https://llm.example.internal \
  .venv/bin/python scripts/lab/setup_web_client.py
"""
import base64
import json
import os
import subprocess
import sys
import urllib.parse

import httpx

NS = os.getenv("LAB_NAMESPACE", "private-ai-lab")
KC = os.environ["KC_URL"].rstrip("/")
REALM, CLIENT = "private-ai", "private-ai-web"
def _verify():
    """시스템 CA(공인 인증서 도메인) + lab 내부 CA(NodePort) 둘 다 신뢰."""
    import ssl
    ctx = ssl.create_default_context()
    if os.getenv("AI_CA_FILE"):
        ctx.load_verify_locations(cafile=os.environ["AI_CA_FILE"])
    return ctx


VERIFY = _verify()


def origins():
    out = []
    for o in os.environ["WEB_ORIGINS"].split(","):
        o = o.strip().rstrip("/")
        u = urllib.parse.urlsplit(o)
        if u.scheme != "https" or not u.hostname or u.path or u.query or "*" in o:
            sys.exit(f"WEB_ORIGINS 항목은 https://host[:port] 형식이어야 합니다: {o}")
        out.append(o)
    return out


def admin_secret(key):
    out = subprocess.run(["kubectl", "-n", NS, "get", "secret", "keycloak-bootstrap-admin", "-o", "json"],
                         check=True, capture_output=True, text=True).stdout
    return base64.b64decode(json.loads(out)["data"][key]).decode()


def main():
    web = origins()
    http = httpx.Client(verify=VERIFY, trust_env=False, timeout=30)
    r = http.post(f"{KC}/realms/master/protocol/openid-connect/token",
                  data={"grant_type": "password", "client_id": "admin-cli",
                        "username": admin_secret("username"), "password": admin_secret("password")})
    r.raise_for_status()
    h = {"Authorization": "Bearer " + r.json()["access_token"]}
    base = f"{KC}/admin/realms/{REALM}"
    rep = {
        "clientId": CLIENT, "name": "Private AI Web", "enabled": True, "publicClient": True,
        "standardFlowEnabled": True, "directAccessGrantsEnabled": False, "implicitFlowEnabled": False,
        "serviceAccountsEnabled": False, "frontchannelLogout": False, "fullScopeAllowed": True,
        "redirectUris": [o + "/" for o in web], "webOrigins": web,
        "attributes": {"pkce.code.challenge.method": "S256", "post.logout.redirect.uris": "##".join(o + "/" for o in web)},
        "protocolMappers": [{"name": "private-ai-api-audience", "protocol": "openid-connect",
                             "protocolMapper": "oidc-audience-mapper",
                             "config": {"included.client.audience": "private-ai-api", "access.token.claim": "true",
                                        "id.token.claim": "false"}}],
    }
    found = http.get(base + "/clients", headers=h, params={"clientId": CLIENT}).json()
    if found:
        cid = found[0]["id"]
        rep.pop("protocolMappers")
        http.put(f"{base}/clients/{cid}", headers=h, json={**found[0], **rep}).raise_for_status()
        mappers = http.get(f"{base}/clients/{cid}/protocol-mappers/models", headers=h).json()
        if not any(m["name"] == "private-ai-api-audience" for m in mappers):
            http.post(f"{base}/clients/{cid}/protocol-mappers/models", headers=h, json={
                "name": "private-ai-api-audience", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
                "config": {"included.client.audience": "private-ai-api", "access.token.claim": "true",
                           "id.token.claim": "false"}}).raise_for_status()
        print("[1] client private-ai-web 갱신")
    else:
        http.post(base + "/clients", headers=h, json=rep).raise_for_status()
        cid = http.get(base + "/clients", headers=h, params={"clientId": CLIENT}).json()[0]["id"]
        print("[1] client private-ai-web 생성")
    scopes = {c["name"]: c["id"] for c in http.get(base + "/client-scopes", headers=h).json()}
    have = {c["name"] for c in http.get(f"{base}/clients/{cid}/default-client-scopes", headers=h).json()}
    for name in ("basic", "acr", "roles", "profile"):
        if name in scopes and name not in have:
            http.put(f"{base}/clients/{cid}/default-client-scopes/{scopes[name]}", headers=h).raise_for_status()
    print("[2] redirect/origin:", ", ".join(web))
    print("[3] 기본 scope: basic, acr, roles, profile / audience: private-ai-api")


if __name__ == "__main__":
    main()
