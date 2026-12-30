# Air-gap distribution
External collector: `python3 services/search/collector.py --external-zone` only in approved internet zone. Inspect errors, source data, review, malware scan, sign with approved RSA/ECDSA private key kept outside air-gap runtime: `openssl dgst -sha256 -sign /secure/signing.key -out releases.sig releases.json`. Transfer approved JSON + signature by authorized offline media. Independently provision trusted public key via approved process. Import: `bash deploy/airgap/import-snapshot.sh /media/releases.json /media/releases.sig /trusted/public.pem /private/data/releases.json`. 검증: 서명 → 크기/JSON → 스키마(필드 고정, repo allowlist, version 형식, source URL은 해당 repo의 GitHub releases만) → 최신성(`MAX_AGE_DAYS`, 기본 30일, 미래 시각 거부) → anti-rollback(기존본보다 collected_at이 새로워야 함) → 원자적 교체. Mount destination read-only to API. 서명은 출처/무결성만 보장하며 내용의 사실성은 보장하지 않는다. Never trust signing key from same untrusted bundle.
Prepare approved image digests, SBOMs, signatures, wheelhouse, npm tarballs, rust crates, WebView runtime, model digest, internal CA, offline vulnerability database in repository. Build using `--no-index`; disable telemetry/cloud; verify DNS/HTTP/HTTPS egress is denied. No automated network bridge for strict air-gap.


## 일반 반입 번들(wheel, 이미지 tar, 모델, SBOM)
외부 구역: `bash deploy/airgap/bundle-create.sh BUNDLE_DIR /secure/signing.key` → `SHA256SUMS`(+`CREATED_AT`) 생성 및 서명.
내부 구역: `bash deploy/airgap/bundle-verify.sh BUNDLE_DIR /trusted/public.pem` → 서명, 해시, 목록 외 파일, 누락, 심볼릭 링크, `..`/절대 경로를 모두 거부.

절차(권장)
1. 외부 구역에서 수집: `pip download --only-binary=:all: -r requirements.lock -d wheelhouse` (Python/플랫폼 고정), `docker save <image>@sha256:...`, 모델 파일, SBOM.
2. 악성코드/취약점 검사 → 승인자 검토 기록 → `bundle-create.sh` 서명.
3. 승인 매체로 이동 → 내부에서 `bundle-verify.sh` → 통과분만 내부 레지스트리/저장소 반입.
4. 이미지는 `docker build --network=none`으로 재빌드 가능(wheelhouse/SHA256SUMS 검사 포함).
5. Ollama 모델: 외부에서 받은 모델 디렉터리(`~/.ollama/models` blobs/manifests)를 번들로 반입 후 `ollama list` digest를 `OLLAMA_MODEL_DIGEST`와 대조(`/readyz`가 불일치 시 not_ready). 기존 Ollama 변경은 별도 승인.
