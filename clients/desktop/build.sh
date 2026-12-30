#!/usr/bin/env bash
# Private AI 데스크톱 앱 빌드(Linux: deb/rpm/AppImage, macOS: dmg). 결과: dist/desktop/ + SHA256SUMS
# 사용: PAI_DEFAULT_SERVER=https://llm.example.com ./build.sh   (기본 서버 없이 빌드하면 첫 실행 시 서버 입력 화면)
set -euo pipefail
cd "$(dirname "$0")"
OUT=../../dist/desktop
case "$(uname -s)" in
  Linux)  BUNDLES=deb,rpm,appimage ;;
  Darwin) BUNDLES=dmg ;;
  *) echo "Windows는 build.ps1을 사용하세요" >&2; exit 2 ;;
esac
if [[ -n "${PAI_DEFAULT_SERVER:-}" && "$PAI_DEFAULT_SERVER" != https://* ]]; then
  echo "PAI_DEFAULT_SERVER는 https:// 주소여야 합니다" >&2; exit 2
fi
npm ci --no-audit --no-fund
(cd src-tauri && cargo test --release --lib)
npx tauri build --bundles "$BUNDLES" ${TARGET:+--target "$TARGET"}
mkdir -p "$OUT"
B=src-tauri/target/${TARGET:+$TARGET/}release/bundle
find "$B" -maxdepth 2 -type f \( -name '*.deb' -o -name '*.rpm' -o -name '*.AppImage' -o -name '*.dmg' \) -exec cp {} "$OUT/" \;
(cd "$OUT" && for f in *; do [[ "$f" == SHA256SUMS ]] || sha256sum "$f"; done > SHA256SUMS 2>/dev/null || shasum -a 256 $(ls | grep -v SHA256SUMS) > SHA256SUMS)
ls -la "$OUT"
