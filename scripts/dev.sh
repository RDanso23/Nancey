#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade "pip>=26.2"
pip install -e "backend[dev]"

if [ ! -d frontend/node_modules ]; then
  (cd frontend && npm install)
fi

printf "\nBackend:  http://localhost:8000\nFrontend: http://localhost:3000\n\n"
printf "Start backend with:  source .venv/bin/activate && uvicorn app.main:app --reload --app-dir backend\n"
printf "Start frontend with: cd frontend && npm run dev\n"
