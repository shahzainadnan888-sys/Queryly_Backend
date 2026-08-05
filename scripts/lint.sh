#!/usr/bin/env bash
# Format, lint and test the project.
set -euo pipefail

cd "$(dirname "$0")/.."

uv run ruff format app tests scripts db
uv run ruff check --fix app tests scripts db
uv run pytest
