#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
API="$ROOT/apps/api"
WEB="$ROOT/apps/web"
[ -x "$API/.venv/bin/python" ] || { echo "Run ./scripts/setup.sh first"; exit 1; }
[ -d "$WEB/node_modules" ] || { echo "Run ./scripts/setup.sh first"; exit 1; }
(cd "$API" && .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload) &
API_PID=$!
trap 'kill "$API_PID" 2>/dev/null || true' EXIT INT TERM
cd "$WEB"
echo "RINGO SCRAPER UI: http://localhost:3000"
echo "API docs:          http://127.0.0.1:8000/docs"
npm run dev
