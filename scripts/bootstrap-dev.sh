#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m venv .venv
if [[ "${ALLOW_ONLINE_DEPS:-0}" == 1 ]]; then
  .venv/bin/python -m pip install -r requirements-dev.txt
else
  .venv/bin/python -m pip install --no-index --find-links wheelhouse -r requirements-dev.txt
fi
printf '%s\n' 'Ready: source .venv/bin/activate; make test'
