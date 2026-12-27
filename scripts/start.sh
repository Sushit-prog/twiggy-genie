#!/usr/bin/env bash
set -euo pipefail

: "${PORT:=8000}"

uv run --no-sync twiggy-db init
uv run --no-sync twiggy-db seed
exec uv run --no-sync uvicorn twiggy_genie.api.app:app --host 0.0.0.0 --port "$PORT"
