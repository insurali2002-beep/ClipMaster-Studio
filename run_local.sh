#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
echo "ClipMaster Studio -> http://localhost:8000"
exec uvicorn app.main:app --host 127.0.0.1 --port 8000
