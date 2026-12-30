#!/usr/bin/env bash
# Linux/macOS: pai 명령 설치 (~/.local/bin). 사용: bash install.sh [https://서버] [내부CA.crt]
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
command -v python3 >/dev/null || { echo "python3(3.10+)가 필요합니다"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3,10))' || { echo "Python 3.10 이상이 필요합니다"; exit 1; }
mkdir -p "$HOME/.local/bin"
install -m 0755 "$here/pai" "$HOME/.local/bin/pai"
echo "설치됨: $HOME/.local/bin/pai"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "PATH에 추가하세요: export PATH=\"\$HOME/.local/bin:\$PATH\"";; esac
if [[ -n "${1:-}" ]]; then "$HOME/.local/bin/pai" config --server "$1" ${2:+--ca-file "$2"} >/dev/null && echo "서버 설정: $1"; fi
echo "시작: pai login  →  pai"
