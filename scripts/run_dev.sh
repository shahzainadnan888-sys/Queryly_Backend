#!/usr/bin/env bash
# Start the API with auto-reload for local development.
set -euo pipefail

cd "$(dirname "$0")/.."

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"

exec uv run uvicorn app.main:app --reload --host "$HOST" --port "$PORT"
