#!/usr/bin/env bash
# LAB ONLY: 템플릿을 실제 lab 값으로 렌더링한다. 결과(deploy/lab/out)는 Git에 넣지 않는다(.gitignore).
# 필수: LAB_HOST(사용자/파드가 접근할 노드 IP), ORCH_IMAGE(digest 고정 이미지)
set -euo pipefail
cd "$(dirname "$0")"
: "${LAB_HOST:?LAB_HOST required (node IP reachable from clients)}"
: "${ORCH_IMAGE:?ORCH_IMAGE required (registry/repo@sha256:...)}"
export LAB_HOST ORCH_IMAGE
export KEYCLOAK_IMAGE="${KEYCLOAK_IMAGE:-quay.io/keycloak/keycloak:26.8.2}"
export KEYCLOAK_NODEPORT="${KEYCLOAK_NODEPORT:-30843}"
export ORCH_NODEPORT="${ORCH_NODEPORT:-30844}"
export POSTGRES_IMAGE="${POSTGRES_IMAGE:-docker.io/library/postgres:18.7@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328}"
export NODELOCAL_DNS="${NODELOCAL_DNS:-169.254.25.10}"
export OLLAMA_MODEL_DIGEST="${OLLAMA_MODEL_DIGEST:-}"
# 도메인(선택): PUBLIC_HOST=llm.example.internal 이면 사용자용 Keycloak 주소가 https://<도메인>/auth
export PUBLIC_HOST="${PUBLIC_HOST:-}"
if [[ -n "$PUBLIC_HOST" ]]; then
  [[ "$PUBLIC_HOST" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || { echo "PUBLIC_HOST must be a hostname" >&2; exit 2; }
  export KC_PUBLIC_URL="https://${PUBLIC_HOST}/auth"
else
  export KC_PUBLIC_URL="https://${LAB_HOST}:${KEYCLOAK_NODEPORT:-30843}"
fi
export POD_CIDR="${POD_CIDR:-10.233.64.0/18}"
# 웹 검색(선택): SEARXNG_IMAGE(digest 고정)가 있으면 out/search/ 생성 + orchestrator에 검색 주소 설정
export SEARXNG_IMAGE="${SEARXNG_IMAGE:-}"
if [[ -n "$SEARXNG_IMAGE" ]]; then
  [[ "$SEARXNG_IMAGE" == *@sha256:* ]] || { echo "SEARXNG_IMAGE must be pinned by digest" >&2; exit 2; }
  export AI_SEARCH_URL="http://searxng.private-ai-search.svc.cluster.local:8080"
else
  export AI_SEARCH_URL=""
fi
export GATEWAY_NAME="${GATEWAY_NAME:-gateway}" GATEWAY_NAMESPACE="${GATEWAY_NAMESPACE:-default}"
# 보조 도메인(선택, 쉼표): 같은 웹/API를 다른 이름으로 제공. 로그인은 PUBLIC_HOST로 이동
export EXTRA_HOSTS="${EXTRA_HOSTS:-}"
eval "$(python3 - <<'PY'
import json, os, re, shlex
hosts = [h for h in [os.environ["PUBLIC_HOST"], *os.environ["EXTRA_HOSTS"].split(",")] if h.strip()]
hosts = list(dict.fromkeys(h.strip() for h in hosts))
for h in hosts:
    if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", h): raise SystemExit(f"invalid host {h}")
refs = [{"name": os.environ["GATEWAY_NAME"], "namespace": os.environ["GATEWAY_NAMESPACE"],
         "sectionName": ("https-pai-" + re.sub(r"[^a-z0-9-]", "-", h.split(".")[0]))[:63]} for h in hosts]
print("export DOMAIN_HOSTS=" + shlex.quote(" ".join(hosts)))
print("export DOMAIN_HOSTS_JSON=" + shlex.quote(json.dumps(hosts)))
print("export HTTPS_PARENT_REFS=" + shlex.quote(json.dumps(refs)))
PY
)"
export CLUSTER_ISSUER="${CLUSTER_ISSUER:-letsencrypt-clusterissuer-public}"
[[ "$LAB_HOST" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "LAB_HOST must be an IPv4 address" >&2; exit 2; }
mkdir -p out && find out -maxdepth 1 -type f \( -name "*.yaml" -o -name "*.json" -o -name "*.sh" -o -name "*.sql" \) -delete
for f in templates/*.yaml; do
  python3 - "$f" "out/$(basename "$f")" <<'PY'
import os, re, sys
src = open(sys.argv[1], encoding="utf-8").read()
def sub(m):
    k = m.group(1)
    if k not in os.environ: raise SystemExit(f"missing {k}")
    return os.environ[k]
open(sys.argv[2], "w", encoding="utf-8").write(re.sub(r"\$\{([A-Z_]+)\}", sub, src))
PY
done
if [[ -n "$PUBLIC_HOST" ]]; then   # 도메인 리소스(공용 Gateway에 붙음): 별도 디렉터리, 별도 승인 후 적용
  mkdir -p out/domain && find out/domain -maxdepth 1 -type f -delete
  for f in domain/*; do
    python3 - "$f" "out/domain/$(basename "$f")" <<'PY'
import os, re, sys
src = open(sys.argv[1], encoding="utf-8").read()
def sub(m):
    k = m.group(1)
    if k not in os.environ: raise SystemExit(f"missing {k}")
    return os.environ[k]
open(sys.argv[2], "w", encoding="utf-8").write(re.sub(r"\$\{([A-Z_]+)\}", sub, src))
PY
  done
fi
if [[ -n "$SEARXNG_IMAGE" ]]; then
  mkdir -p out/search && python3 - search/searxng.yaml out/search/searxng.yaml <<'PY'
import os, re, sys
src = open(sys.argv[1], encoding="utf-8").read()
open(sys.argv[2], "w", encoding="utf-8").write(re.sub(r"\$\{(SEARXNG_IMAGE)\}", lambda m: os.environ[m.group(1)], src))
PY
fi
cp ../../identity/private-ai-realm.json out/
cp ../sql/000_init_roles.sh ../sql/schema/001_sessions_rls.sql ../sql/schema/002_purger.sql out/
kubectl kustomize out >/dev/null
[[ -n "$PUBLIC_HOST" ]] && echo "domain hosts: $DOMAIN_HOSTS (Gateway: python3 scripts/lab/gateway_listeners.py $DOMAIN_HOSTS)"
echo "rendered: deploy/lab/out (apply: kubectl apply -k deploy/lab/out)"
