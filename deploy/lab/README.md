# Lab 배포 (개발·테스트 전용)

운영 적용 금지. open-webui·Gateway는 변경하지 않는다. 기존 Ollama는 2026-12-09 승인된 변경만 적용(ClusterIP 전환, pull 제거·digest 고정·병렬 1 — docs/03-security.md, 원복은 §6).

## 구성
```
[CLI/브라우저] --https NodePort 30843--> Keycloak 26.8.2 (dev-file DB, PVC)
[CLI]          --https NodePort 30844--> ai-orchestrator (1 replica, 단일 GPU queue)
ai-orchestrator --https svc:8443--> Keycloak (JWKS, userinfo)
ai-orchestrator --http 11434-->    default/gemma4-ollama (ClusterIP)
ai-orchestrator --tls 5432-->      pai-postgres (RLS, verify-full)
그 외 egress: 차단 (NetworkPolicy default deny + DNS만 허용)
```
- namespace `private-ai-lab` (PSS restricted)
- TLS: cert-manager self-signed lab CA (`lab-ca` Secret). 클라이언트는 `lab-ca.crt`(공개 인증서)를 신뢰.
- 이미지: `registry.local.cloud:5000/private-ai/orchestrator@sha256:...` (오프라인 빌드)

## 1. 렌더링/적용 (승인 후)
```bash
cp deploy/lab/lab.env.example deploy/lab/lab.env   # 값 입력, Git 제외
set -a; . deploy/lab/lab.env; set +a
bash deploy/lab/render.sh
kubectl apply -k deploy/lab/out
```
## 2. Keycloak 관리자 Secret (운영자가 직접)
```bash
read -rp 'admin id: ' u; read -rsp 'admin pw: ' p; echo
kubectl -n private-ai-lab create secret generic keycloak-bootstrap-admin --from-literal=username="$u" --from-literal=password="$p"
unset p
```
bootstrap 관리자는 임시 계정이다. 로그인 후 영구 관리자 계정을 만들고 bootstrap 계정을 삭제/비활성화한다.

## 2-1. PostgreSQL Secret (운영자가 직접)
```bash
read -rsp 'postgres superuser pw: ' p; echo; read -rsp 'app(pai_app) pw: ' q; echo
kubectl -n private-ai-lab create secret generic pai-postgres --from-literal=postgres-password="$p" --from-literal=app-password="$q"
unset p q
```
최초 기동 시에만 역할/스키마가 생성된다(PVC 재사용 시 비밀번호 변경은 DB에서 별도 수행).

## 2-2. 감사 로그 가명 salt (선택, 운영자가 직접)
```bash
kubectl -n private-ai-lab create secret generic pai-audit --from-literal=salt="$(openssl rand -hex 32)"
```
없으면 프로세스마다 임의 salt → 재시작/워크로드 간 가명이 달라져 로그 상관 분석 불가. salt를 바꾸면 이전 로그와 가명이 이어지지 않는다.

## 3. 클라이언트 준비
```bash
kubectl -n private-ai-lab get secret lab-ca -o jsonpath='{.data.ca\.crt}' | base64 -d > ~/lab-ca.crt
export AI_CA_FILE=~/lab-ca.crt
export KC_URL=https://<LAB_HOST>:30843
export AI_OIDC_ISSUER=$KC_URL/realms/private-ai
export AI_API_URL=https://<LAB_HOST>:30844
```
Admin Console: `$KC_URL/admin/` (브라우저에 lab CA 신뢰 추가 필요)

## 4. 자동 검증 (계정 수명주기 + 권한 + 격리)
```bash
.venv/bin/python scripts/lab/keycloak_lifecycle_test.py                  # 계정·권한·격리·스트리밍
.venv/bin/python scripts/lab/keycloak_lifecycle_test.py --restart-check  # + orchestrator 재시작 후 PostgreSQL 영속성
```
`labtest-*` 합성 계정을 만들고 검증 후 삭제한다. 비밀번호는 출력/저장하지 않는다.

## 5. 수동 테스트 (CLI)
```bash
python3 clients/cli/pai.py login            # 브라우저 PKCE 로그인
python3 clients/cli/pai.py login --no-browser  # 원격 서버: URL을 노트북 브라우저에서 열고
                                             #   ssh -L 18765:127.0.0.1:18765 <이 서버> 로 터널
python3 clients/cli/pai.py me
python3 clients/cli/pai.py ask "Kubernetes와 Kubespray의 차이를 설명해줘"
python3 clients/cli/pai.py chat "스트리밍으로 답해줘"          # SSE, Ctrl+C 취소
python3 clients/cli/pai.py chat --session <ID> "이어서 질문"
python3 clients/cli/pai.py session new
python3 clients/cli/pai.py session say <ID> "질문"
python3 clients/cli/pai.py job submit "긴 질문" ; python3 clients/cli/pai.py job cancel <JOB>
python3 clients/cli/pai.py queue
python3 clients/cli/pai.py logout
```
Keycloak Admin Console에서 사용자 생성(Users → Add user, Credentials Temporary ON, Groups `ai-users`/`ai-engineers`),
Enabled OFF, Sessions → Sign out 후 최대 30초(`AI_REVOCATION_CACHE_SECONDS`) 내 API 401을 확인한다.

## 5-0. 데이터 삭제
```bash
python3 clients/cli/pai.py data delete --yes   # 본인 session/메시지 전체 삭제(DELETE /api/v1/me/data)
```

## 5-1. 실제 Ollama 테스트 (개발 호스트)
Ollama는 ClusterIP라 port-forward로 접근한다.
```bash
kubectl port-forward -n default svc/gemma4-ollama 21434:11434 &
AI_LIVE_OLLAMA_URL=http://127.0.0.1:21434 make test-live
kill %1
```

## 6. 정리(원복)
```bash
kubectl delete namespace private-ai-lab        # PVC(Keycloak, PostgreSQL) 포함 삭제
# 기존 Ollama 변경 원복(필요 시)
kubectl apply -f deploy/lab/backup/ollama-svc.backup.yaml      # NodePort 복구 시 nodePort 충돌 여부 확인
kubectl rollout undo deploy/gemma4-ollama -n default
```
레지스트리 이미지는 별도로 삭제한다.

## 7. 삭제 계정 데이터 정리(purge)
최초 1회 운영자가 자격을 구성한다(값은 화면에 출력되지 않음, 재실행 안전):
```bash
KC_URL=https://<LAB_HOST>:30843 AI_CA_FILE=deploy/lab/out/lab-ca.crt .venv/bin/python scripts/lab/setup_purger.py
```
- Keycloak `private-ai-purger`(service account, view-users만) → Secret `pai-purger`
- DB 역할 `pai_purger`(owner_sub/updated_at 조회 + session 삭제만, 내용 열람 불가) → Secret `pai-postgres/purger-password`

실행(기본 dry-run, 매일 03:17):
```bash
kubectl -n private-ai-lab create job purge-manual-$(date +%s) --from=cronjob/pai-purger
kubectl -n private-ai-lab logs job/<위 job 이름>     # {"status":"ok","mode":"dry-run","orphan_owners":N,...}
# 실제 삭제 활성화
kubectl -n private-ai-lab patch configmap pai-purger-config --type merge -p '{"data":{"AI_PURGE_APPLY":"true"}}'
```
Keycloak 26.8.2+: Admin API 호출 client에는 `kc-admin-api` scope가 필요하다(setup 스크립트가 부여, 없으면 401).
1회만 실제 삭제(CronJob 설정은 유지):
```bash
J=purge-apply-$(date +%s); kubectl -n private-ai-lab create job $J --from=cronjob/pai-purger --dry-run=client -o json \
 | python3 -c "import json,sys;j=json.load(sys.stdin);j['spec']['template']['spec']['containers'][0]['env'].append({'name':'AI_PURGE_APPLY','value':'true'});print(json.dumps(j))" \
 | kubectl apply -f -
```
안전장치: IdP 사용자 0명/개수 불일치 시 중단, 삭제 대상 소유자가 50% 및 20명을 동시에 넘으면 중단. 비활성(disabled) 계정은 삭제하지 않는다.

## 8. 도메인 접속(VPN 내부 DNS)
`lab.env`에 `PUBLIC_HOST=<도메인>`(DNS only, Gateway 내부 IP) 설정 후 렌더링. 도메인 리소스는 `out/domain/`에 별도 생성되며 **공용 Gateway를 바꾸므로 승인 후** 적용:
```bash
kubectl apply -f deploy/lab/out/domain/10-certificate.yaml          # 전용 인증서 + ReferenceGrant
kubectl patch gateway gateway -n default --type json --patch-file deploy/lab/out/domain/gateway-listener-patch.json
kubectl apply -f deploy/lab/out/domain/30-httproute.yaml
kubectl apply -k deploy/lab/out
```
- 사용자: `https://<도메인>/`(웹·PWA), CLI `pai config --server https://<도메인>`
- 관리 콘솔/Admin API는 내부 NodePort(`https://<LAB_HOST>:30843/admin/`)만. 도메인의 `/auth/admin`, master realm은 404.
- **필수(도메인 적용 후 1회)**: master realm 속성 `frontendUrl`을 `https://<LAB_HOST>:30843`으로 설정. 안 하면 관리 콘솔이 "Timeout when waiting for 3rd party check iframe message"로 열리지 않음(로그인 확인 iframe을 차단된 도메인에서 불러옴). Admin Console → master realm → Realm settings → General → Frontend URL.
- 웹 로그인 client: `WEB_ORIGINS=https://<도메인> ... scripts/lab/setup_web_client.py`
- 도메인 기준 E2E: `KC_URL=https://<도메인>/auth KC_ADMIN_URL=https://<LAB_HOST>:30843 AI_API_URL=https://<도메인>`
- Cloudflare 프록시(주황 구름) 도메인에는 연결하지 않는다(질문·답변이 외부 서비스를 통과).
- 원복: 리스너 제거 `kubectl patch gateway gateway -n default --type json -p '[{"op":"remove","path":"/spec/listeners/<index>"}]'`(index 확인 후), HTTPRoute/Certificate 삭제, `PUBLIC_HOST` 비우고 재렌더링·적용.

## 9. 웹 검색(Mode B, SearXNG)
- `lab.env`에 `SEARXNG_IMAGE=<내부 미러>@sha256:...` → 렌더링 시 `out/search/searxng.yaml` 생성, orchestrator `AI_SEARCH_URL` 설정.
- 적용: `kubectl apply -f deploy/lab/out/search/searxng.yaml && kubectl apply -k deploy/lab/out`
- 사용 권한: Keycloak 그룹 `ai-engineers`(역할 engineer). 웹 "웹 검색" 토글, CLI `/search on`, `pai -p "질문" --search`.
- 민감어(검색어에서 제거): IP 주소, 계정(이메일·"계정/아이디: 값"), 이름(직함 문맥 3음절·"이름:" 표기·영문 호칭), 전화번호. 고객명 등은 금지어 파일(`AI_SEARCH_DENY_FILE`, 한 줄 하나)을 ConfigMap으로 마운트.
- 통로: `private-ai-search`만 인터넷 80/443(사설 대역 제외), 입력은 orchestrator만. 끄기: `SEARXNG_IMAGE` 비우고 재렌더링·적용, `kubectl delete namespace private-ai-search`.

## 알려진 lab 한계
- Keycloak dev-file DB, PostgreSQL 1 replica(NFS PVC): 백업·HA 없음. 운영은 HA + 백업 + 암호화.
- NodePort 직접 노출(내부망)은 관리·테스트용으로 유지. 사용자 경로는 Gateway 도메인. Gateway↔Pod 구간은 클러스터 내부 평문(NGF 1.6.1/Gateway API 1.5.1 BackendTLSPolicy 버전 불일치), NetworkPolicy로 nginx-gateway만 허용. 속도 제한 미적용.
- `41-cilium-nodelocaldns.yaml`은 Cilium + nodelocaldns 환경 전용.
