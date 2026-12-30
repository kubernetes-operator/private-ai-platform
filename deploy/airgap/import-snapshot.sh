#!/usr/bin/env bash
# Usage: import-snapshot.sh /approved/media/releases.json /approved/media/releases.sig /trusted/public.pem /private/data/releases.json
# 검증 순서: 서명(신뢰 공개키) → 크기/JSON/스키마/allowlist → 최신성(MAX_AGE_DAYS) → anti-rollback(기존본보다 새로워야 함) → 원자적 교체
set -euo pipefail
umask 027
[[ $# == 4 ]] || { echo 'Usage: import-snapshot.sh JSON SIG TRUSTED_PUBKEY DEST'; exit 2; }
[[ -f "$1" && -f "$2" && -f "$3" ]] || { echo 'REJECTED: input missing' >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"
validator="${SNAPSHOT_VALIDATOR:-$here/../../services/orchestrator/private_ai/snapshot.py}"
mkdir -p -- "$(dirname "$4")"
tmp=$(mktemp "$(dirname "$4")/.snapshot.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
cp -- "$1" "$tmp"
openssl dgst -sha256 -verify "$3" -signature "$2" "$tmp" >/dev/null || { echo 'REJECTED: signature' >&2; exit 1; }
python3 -I "$validator" validate "$tmp" --previous "$4" --max-age-days "${MAX_AGE_DAYS:-30}"
chmod 640 "$tmp"
mv -f -- "$tmp" "$4"
echo "IMPORTED: $(sha256sum "$4" | cut -d' ' -f1)"
