#!/usr/bin/env bash
# pai 단일 실행 파일(zipapp) 생성: 외부 패키지 없음, Python 3.10+만 필요.
set -euo pipefail
cd "$(dirname "$0")"
out=../../dist/cli; rm -rf "$out"; mkdir -p "$out" build
cp pai.py build/
python3 -m zipapp build -m "pai:entry" -p "/usr/bin/env python3" -o "$out/pai"
cp "$out/pai" "$out/pai.pyz"; cp install.sh install.ps1 "$out/"
rm -rf build
(cd "$out" && sha256sum pai pai.pyz install.sh install.ps1 > SHA256SUMS)
echo "built: dist/cli (pai, pai.pyz, install.sh, install.ps1, SHA256SUMS)"
