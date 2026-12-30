#!/usr/bin/env bash
# 내부(air-gap) 구역 반입 검증. 네트워크 사용 없음.
# Usage: bundle-verify.sh BUNDLE_DIR /trusted/public.pem
# 거부 조건: 서명 불일치, 해시 불일치, 목록에 없는 추가 파일, 절대경로/../ 경로, 심볼릭 링크, 누락 파일.
set -euo pipefail
[[ $# == 2 && -d "$1" && -f "$2" ]] || { echo 'Usage: bundle-verify.sh BUNDLE_DIR TRUSTED_PUBKEY'; exit 2; }
pub="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
cd "$1"
[[ -f SHA256SUMS && -f SHA256SUMS.sig ]] || { echo 'REJECTED: manifest missing' >&2; exit 1; }
openssl dgst -sha256 -verify "$pub" -signature SHA256SUMS.sig SHA256SUMS >/dev/null || { echo 'REJECTED: signature' >&2; exit 1; }
if find . -type l | grep -q .; then echo 'REJECTED: symlink present' >&2; exit 1; fi
listed=$(sed -E 's/^[0-9a-f]{64}  //' SHA256SUMS)
if grep -nvE '^[0-9a-f]{64}  [^/][^[:cntrl:]]*$' SHA256SUMS | grep -q . || grep -qE '(^|/)\.\.(/|$)' <<<"$listed"; then
  echo 'REJECTED: unsafe manifest path' >&2; exit 1
fi
actual=$(find . -type f ! -name SHA256SUMS ! -name SHA256SUMS.sig -printf '%P\n' | LC_ALL=C sort)
if [[ "$(LC_ALL=C sort <<<"$listed")" != "$actual" ]]; then echo 'REJECTED: file set differs from manifest' >&2; exit 1; fi
sha256sum --quiet --strict -c SHA256SUMS || { echo 'REJECTED: checksum' >&2; exit 1; }
echo "VERIFIED: $(wc -l < SHA256SUMS) entries, created $(cat CREATED_AT)"
