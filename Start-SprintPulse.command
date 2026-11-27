#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
if ! command -v python3 >/dev/null || ! command -v npm >/dev/null; then
  echo 'Python 3.11+ and Node.js 20.9+ are required.'
  exit 1
fi
for port in 8000 3000; do
  if lsof -tiTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $port is already in use. Stop that server before starting SprintPulse."
    exit 1
  fi
done
if [ ! -f backend/.env ]; then
  cp backend/.env.example backend/.env
  chmod 600 backend/.env
  echo 'Fill backend/.env with your keys and Nebius model, then run this command again.'
  exit 1
fi
if [ ! -x backend/.venv/bin/python ]; then
  python3 -m venv backend/.venv
fi
REQ_HASH=$(shasum -a 256 backend/requirements.txt | cut -d ' ' -f 1)
if [ ! -f backend/.venv/.requirements-sha ] || [ "$(cat backend/.venv/.requirements-sha)" != "$REQ_HASH" ]; then
  backend/.venv/bin/python -m pip install -r backend/requirements.txt
  echo "$REQ_HASH" > backend/.venv/.requirements-sha
fi
if [ ! -f frontend/node_modules/next/package.json ]; then
  (cd frontend && npm ci)
fi
BACKEND_PID=''
FRONTEND_PID=''
cleanup() {
  [ -z "$BACKEND_PID" ] || kill "$BACKEND_PID" 2>/dev/null || true
  [ -z "$FRONTEND_PID" ] || kill "$FRONTEND_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM
(cd backend && exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000) &
BACKEND_PID=$!
(cd frontend && exec node node_modules/next/dist/bin/next dev --webpack --hostname 127.0.0.1 --port 3000) &
FRONTEND_PID=$!
echo ''
echo 'SprintPulse: http://localhost:3000'
echo 'API documentation: http://127.0.0.1:8000/docs'
echo 'Keep this terminal open. Press Control-C to stop both services.'
wait "$BACKEND_PID" "$FRONTEND_PID"
