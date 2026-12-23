#!/usr/bin/env bash
# Start one bench process (D-127): `run.sh api` (port 8100) or `run.sh worker`.
# Needs BENCH_OWNER (from `seed.py owner`) and optionally BENCH_STORAGE.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${BENCH_OWNER:?run seed.py owner first and export BENCH_OWNER}"
source scripts/bench/env.sh
case "${1:-}" in
  api) exec python -m uv run uvicorn omu.main:create_app --factory --host 127.0.0.1 --port 8100 ;;
  worker) exec python -m uv run arq omu.worker.main.WorkerSettings ;;
  *) echo "usage: run.sh api|worker" >&2; exit 2 ;;
esac
