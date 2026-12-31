#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
echo "Dashboard: http://127.0.0.1:8000/"
exec ./.venv/bin/python -m uvicorn changemind.api:app --reload --port 8000
