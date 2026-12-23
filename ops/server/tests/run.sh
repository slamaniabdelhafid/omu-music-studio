#!/usr/bin/env bash
# Run every ops/server test. CI: OMU_REQUIRE_PG=1 with a Postgres service (.github/workflows/ci.yml).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
status=0
for t in test_*.sh; do
  bash "$t" || status=1
done
exit $status
