#!/usr/bin/env python3
"""LAB ONLY: 삭제 계정 정리 작업(purge) 자격 구성 — 운영자가 직접 1회 실행.

수행(모두 private-ai-lab, 값은 화면/파일에 남기지 않고 stdin으로만 kubectl에 전달):
1. Keycloak realm private-ai에 confidential 서비스 클라이언트 `private-ai-purger` 생성
   (standard/direct/implicit flow 끔, service account만, realm-management `view-users`만 부여)
2. client secret을 Kubernetes Secret `pai-purger`(key: client-secret)로 저장
3. 임의 DB 비밀번호를 생성해 Secret `pai-postgres`에 `purger-password` 키로 추가(이미 있으면 유지)
4. 기존 DB에 마이그레이션 적용: pai_purger LOGIN + schema/002_purger.sql (pai_owner 권한으로)

사용: KC_URL=https://<lab-host>:30843 AI_CA_FILE=deploy/lab/out/lab-ca.crt .venv/bin/python scripts/lab/setup_purger.py
재실행 안전(idempotent).
"""
import base64
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
NS = os.getenv("LAB_NAMESPACE", "private-ai-lab")
KC = os.environ["KC_URL"].rstrip("/")
REALM, CLIENT = "private-ai", "private-ai-purger"
def _verify():
    """시스템 CA(공인 인증서 도메인) + lab 내부 CA(NodePort) 둘 다 신뢰."""
    import ssl
    ctx = ssl.create_default_context()
    if os.getenv("AI_CA_FILE"):
        ctx.load_verify_locations(cafile=os.environ["AI_CA_FILE"])
    return ctx


VERIFY = _verify()


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", NS, *args], input=stdin, check=True, capture_output=True, text=True).stdout


def secret_key(name, key):
    out = kubectl("get", "secret", name, "-o", "json")
    data = json.loads(out).get("data", {})
    return base64.b64decode(data[key]).decode() if key in data else None


def apply_secret(name, data: dict):
    """kubectl apply -f - 로 전달(값이 프로세스 인자/화면에 나오지 않음)."""
    doc = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
           "metadata": {"name": name, "namespace": NS},
           "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}
    kubectl("apply", "-f", "-", stdin=json.dumps(doc))


def main():
    http = httpx.Client(verify=VERIFY, trust_env=False, timeout=30)
    r = http.post(f"{KC}/realms/master/protocol/openid-connect/token",
                  data={"grant_type": "password", "client_id": "admin-cli",
                        "username": secret_key("keycloak-bootstrap-admin", "username"),
                        "password": secret_key("keycloak-bootstrap-admin", "password")})
    r.raise_for_status()
    h = {"Authorization": "Bearer " + r.json()["access_token"]}
    base = f"{KC}/admin/realms/{REALM}"

    # 1. client
    found = http.get(base + "/clients", headers=h, params={"clientId": CLIENT}).json()
    if not found:
        rep = {"clientId": CLIENT, "enabled": True, "publicClient": False, "serviceAccountsEnabled": True,
               "standardFlowEnabled": False, "directAccessGrantsEnabled": False, "implicitFlowEnabled": False,
               "fullScopeAllowed": False, "redirectUris": [], "webOrigins": []}
        http.post(base + "/clients", headers=h, json=rep).raise_for_status()
        found = http.get(base + "/clients", headers=h, params={"clientId": CLIENT}).json()
        print("[1] client private-ai-purger 생성")
    else:
        print("[1] client private-ai-purger 이미 존재")
    cid = found[0]["id"]
    sa = http.get(f"{base}/clients/{cid}/service-account-user", headers=h).json()["id"]
    rm = http.get(base + "/clients", headers=h, params={"clientId": "realm-management"}).json()[0]["id"]
    role = http.get(f"{base}/clients/{rm}/roles/view-users", headers=h).json()
    http.post(f"{base}/users/{sa}/role-mappings/clients/{rm}", headers=h, json=[role]).raise_for_status()
    # fullScopeAllowed=false이므로 토큰에 포함할 역할을 scope mapping으로 명시(최소 권한)
    http.post(f"{base}/clients/{cid}/scope-mappings/clients/{rm}", headers=h, json=[role]).raise_for_status()
    print("[1] service account 역할/scope: realm-management/view-users")
    # 기본 scope 명시:
    # - basic(sub), roles(realm-management 역할)
    # - kc-admin-api: Keycloak 26.8.2부터 Admin REST API가 이 scope와 Admin API audience를 요구(없으면 401).
    #   https://www.keycloak.org/docs/26.8.2/upgrading/ "Admin REST API now enforces an audience check"
    scopes = {c["name"]: c["id"] for c in http.get(base + "/client-scopes", headers=h).json()}
    if "kc-admin-api" not in scopes:
        sys.exit("realm에 kc-admin-api client scope가 없습니다(Keycloak 26.8.2+ 필요). 버전/realm을 확인하세요.")
    have = {c["name"] for c in http.get(f"{base}/clients/{cid}/default-client-scopes", headers=h).json()}
    for name in ("basic", "roles", "kc-admin-api"):
        if name not in have:
            http.put(f"{base}/clients/{cid}/default-client-scopes/{scopes[name]}", headers=h).raise_for_status()
    print("[1] 기본 scope: basic, roles, kc-admin-api")

    # 2. client secret → k8s Secret
    sec = http.get(f"{base}/clients/{cid}/client-secret", headers=h).json()["value"]
    apply_secret("pai-purger", {"client-secret": sec})
    del sec
    print("[2] Secret pai-purger 저장(client-secret)")

    # 3. DB 비밀번호
    current = json.loads(kubectl("get", "secret", "pai-postgres", "-o", "json"))["data"]
    if "purger-password" not in current:
        kubectl("patch", "secret", "pai-postgres", "--type", "merge", "--patch-file", "/dev/stdin",
                stdin=json.dumps({"data": {"purger-password": base64.b64encode(secrets.token_urlsafe(24).encode()).decode()}}))
        print("[3] Secret pai-postgres에 purger-password 추가")
    else:
        print("[3] purger-password 이미 존재")
    pw = secret_key("pai-postgres", "purger-password")

    # 4. 마이그레이션(로컬 소켓, postgres 슈퍼유저) — 비밀번호는 stdin psql 변수로만 전달
    sql_002 = (ROOT / "deploy/sql/schema/002_purger.sql").read_text()
    script = (f"\\set pw '{pw}'\n" if "'" not in pw else "") + """
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='pai_purger') THEN
    CREATE ROLE pai_purger NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;
ALTER ROLE pai_purger LOGIN PASSWORD :'pw';
GRANT CONNECT ON DATABASE pai TO pai_purger;
SET ROLE pai_owner;
""" + sql_002
    try:
        kubectl("exec", "-i", "pai-postgres-0", "--", "psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "pai", stdin=script)
    except subprocess.CalledProcessError as e:
        e.stderr = (e.stderr or "").replace(pw, "***")  # 오류 메시지에 비밀번호가 섞이지 않도록
        raise
    finally:
        del pw, script
    print("[4] DB 마이그레이션 적용(pai_purger LOGIN, 정리 전용 권한/정책)")
    print("완료. CronJob은 기본 dry-run입니다(deploy/lab/README.md §7).")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(f"kubectl 실패: {' '.join(e.cmd[:4])} ... (stderr 일부) {e.stderr[-300:]}")
