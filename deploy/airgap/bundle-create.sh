#!/usr/bin/env bash
# 외부(반출 준비) 구역 전용. 디렉터리의 모든 파일에 대해 SHA256SUMS를 만들고 승인된 키로 서명한다.
# Usage: bundle-create.sh BUNDLE_DIR /secure/signing.key
# 서명 키는 air-gap 런타임에 두지 않는다. 검토/악성코드 검사 후 실행한다.
set -euo pipefail
[[ $# == 2 && -d "$1" && -f "$2" ]] || { echo 'Usage: bundle-create.sh BUNDLE_DIR SIGNING_KEY'; exit 2; }
cd "$1"
rm -f SHA256SUMS SHA256SUMS.sig
find . -type f ! -name SHA256SUMS ! -name SHA256SUMS.sig -printf '%P\n' | LC_ALL=C sort | while IFS= read -r f; do sha256sum -- "$f"; done > SHA256SUMS
date -u +%Y-%m-%dT%H:%M:%SZ > CREATED_AT && sha256sum CREATED_AT >> SHA256SUMS
openssl dgst -sha256 -sign "$2" -out SHA256SUMS.sig SHA256SUMS
echo "bundle signed: $(wc -l < SHA256SUMS) entries"
