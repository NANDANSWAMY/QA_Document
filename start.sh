#!/usr/bin/env bash
# Start everything without Docker: ./start.sh   ->   http://localhost:8000
# Needs Python 3.10+. Creates .venv on first run. Ctrl+C stops the API and the worker.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install --quiet -r requirements.txt
fi

export DOCQA_DATA_DIR="${DOCQA_DATA_DIR:-$PWD/data}"
.venv/bin/python -m app.worker &
WORKER=$!
trap 'kill $WORKER 2>/dev/null || true' EXIT

echo "Open http://localhost:${PORT:-8000}"
.venv/bin/uvicorn app.api:app --host 0.0.0.0 --port "${PORT:-8000}"
