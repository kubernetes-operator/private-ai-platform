"""삭제된 계정·만료 session 정리 작업 (CronJob: `python -m private_ai.purge`).

동작
1. Keycloak 서비스 클라이언트(private-ai-purger, view-users만)로 realm의 현재 사용자 ID 전체 조회.
2. DB(pai_purger 역할: owner_sub/updated_at만 조회 가능, 내용 열람 불가)의 session 소유자와 비교.
3. IdP에 없는 소유자(=삭제된 계정)의 session과 TTL이 지난 session을 삭제(messages는 CASCADE).

안전장치(fail-safe)
- 기본은 dry-run. AI_PURGE_APPLY=true일 때만 삭제.
- IdP 사용자 수가 0이거나 /users/count와 조회 결과가 다르면 중단(IdP 오류로 전체 삭제 방지).
- 삭제 대상 소유자 비율이 AI_PURGE_MAX_FRACTION(기본 0.5)을 넘고 AI_PURGE_MAX_OWNERS(기본 20)도 넘으면 중단.
- 비활성(disabled) 계정은 삭제하지 않는다(계정이 존재하는 한 데이터 유지).

출력/감사에는 개수와 가명 subject만 남기고 원 subject·내용은 기록하지 않는다.
환경: OIDC_ADMIN_BASE(https://<kc>/admin/realms/<realm>), OIDC_TOKEN_URL, AI_PURGER_CLIENT_ID,
      AI_PURGER_CLIENT_SECRET(Secret), OIDC_CA_FILE, PG*(PGUSER=pai_purger, PGPASSWORD=Secret).
"""
import json
import logging
import os
import ssl
import sys

import httpx

from .audit import audit, pseudonym

log = logging.getLogger("private_ai.purge")


class PurgeAborted(Exception):
    pass


def _verify():
    ctx = ssl.create_default_context()
    if os.getenv("OIDC_CA_FILE"):
        ctx.load_verify_locations(cafile=os.environ["OIDC_CA_FILE"])
    return ctx


def idp_user_ids(http: httpx.Client, admin_base: str, token_url: str, client_id: str, client_secret: str, page=500):
    r = http.post(token_url, data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret})
    if r.status_code != 200:
        raise PurgeAborted(f"idp token failed ({r.status_code})")
    h = {"Authorization": "Bearer " + r.json()["access_token"]}
    c = http.get(admin_base + "/users/count", headers=h)
    if c.status_code != 200:
        raise PurgeAborted(f"idp count failed ({c.status_code})")
    expected = int(c.json())
    ids, first = set(), 0
    while True:
        r = http.get(admin_base + "/users", headers=h, params={"briefRepresentation": "true", "first": first, "max": page})
        if r.status_code != 200:
            raise PurgeAborted(f"idp list failed ({r.status_code})")
        batch = r.json()
        ids.update(u["id"] for u in batch if isinstance(u, dict) and u.get("id"))
        if len(batch) < page:
            break
        first += page
    if not ids:
        raise PurgeAborted("idp returned zero users (refusing to treat all owners as deleted)")
    if len(ids) != expected:
        raise PurgeAborted(f"idp user listing inconsistent ({len(ids)} != {expected})")
    return ids


def plan(owners: set[str], idp_ids: set[str], max_fraction=0.5, max_owners=20):
    orphans = owners - idp_ids
    if orphans and len(orphans) > max_owners and len(orphans) > max_fraction * max(len(owners), 1):
        raise PurgeAborted(f"too many orphan owners ({len(orphans)}/{len(owners)})")
    return orphans


def db_owners(conn):
    return {r[0] for r in conn.execute("SELECT DISTINCT owner_sub FROM pai.sessions").fetchall()}


def apply(conn, orphans, ttl_seconds):
    with conn.transaction():
        n_orphan = 0
        for sub in orphans:
            n_orphan += conn.execute("DELETE FROM pai.sessions WHERE owner_sub = %s", (sub,)).rowcount
        n_expired = conn.execute("DELETE FROM pai.sessions WHERE updated_at < now() - make_interval(secs => %s)",
                                 (ttl_seconds,)).rowcount
    return n_orphan, n_expired


def count_expired(conn, ttl_seconds):
    return conn.execute("SELECT count(*) FROM pai.sessions WHERE updated_at < now() - make_interval(secs => %s)",
                        (ttl_seconds,)).fetchone()[0]


def run(conn, http, env=os.environ):
    apply_mode = env.get("AI_PURGE_APPLY", "false").lower() == "true"
    ttl = int(env.get("AI_SESSION_TTL_SECONDS", "86400"))
    ids = idp_user_ids(http, env["OIDC_ADMIN_BASE"].rstrip("/"), env["OIDC_TOKEN_URL"],
                       env.get("AI_PURGER_CLIENT_ID", "private-ai-purger"), env["AI_PURGER_CLIENT_SECRET"])
    owners = db_owners(conn)
    orphans = plan(owners, ids, float(env.get("AI_PURGE_MAX_FRACTION", "0.5")), int(env.get("AI_PURGE_MAX_OWNERS", "20")))
    result = {"mode": "apply" if apply_mode else "dry-run", "idp_users": len(ids), "db_owners": len(owners),
              "orphan_owners": len(orphans), "orphan_owner_ids": sorted(pseudonym(s) for s in orphans)}
    if apply_mode:
        result["deleted_orphan_sessions"], result["deleted_expired_sessions"] = apply(conn, orphans, ttl)
    else:
        result["expired_sessions"] = count_expired(conn, ttl)
    audit("purge", None, status=200, reason=result["mode"])
    return result


def main():
    import psycopg
    logging.basicConfig(level="INFO", format="%(message)s")
    try:
        with httpx.Client(verify=_verify(), trust_env=False, follow_redirects=False, timeout=15) as http, \
                psycopg.connect("", autocommit=True, application_name="private-ai-purger") as conn:
            result = run(conn, http)
    except PurgeAborted as exc:
        print(json.dumps({"status": "aborted", "reason": str(exc)}))
        audit("purge", None, status=409, reason="aborted")
        return 2
    print(json.dumps({"status": "ok", **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
