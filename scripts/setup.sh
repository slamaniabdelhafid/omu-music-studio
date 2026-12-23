#!/usr/bin/env bash
# Bootstrap the OMU dev environment (Linux/macOS/WSL/Git Bash).
#   1. .env from .env.example with a real random APP_SECRET_KEY (never a placeholder)
#   2. Postgres/Redis/Qdrant via Docker Compose
#   3. Python deps (uv) + DB migrations, web deps (npm)
# Generation itself needs a GPU worker: set ACE_STEP_BASE_URL + MUSIC_PROVIDER=ace_step
# once one is rented. Until then providers stay on mocks (dev only).
set -euo pipefail
cd "$(dirname "$0")/.."

PY=$(command -v python3 || command -v python)
UV="uv"; command -v uv >/dev/null || UV="$PY -m uv"

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi
"$PY" - <<'PYEOF'
import pathlib, re, secrets
p = pathlib.Path(".env"); s = p.read_text(encoding="utf-8")
if re.search(r"(?m)^APP_SECRET_KEY=\s*$", s):
    s = re.sub(r"(?m)^APP_SECRET_KEY=\s*$", "APP_SECRET_KEY=" + secrets.token_urlsafe(48), s)
    p.write_text(s, encoding="utf-8"); print("Generated APP_SECRET_KEY")
PYEOF

docker compose up -d --wait postgres redis qdrant

(cd apps/api && $UV sync && $UV run alembic upgrade head)
(cd apps/web && npm install)

cat <<'MSG'

OMU dev stack ready. Everything binds to loopback (this machine only).
  API:    cd apps/api && uv run uvicorn omu.main:create_app --factory --reload --host 127.0.0.1
  Worker: cd apps/api && uv run arq omu.worker.main.WorkerSettings
  Web:    cd apps/web && npm run dev        (binds localhost; open http://localhost:3000)

PERSONAL_MODE=true (the default) means no login and no credits: anyone who can reach
these ports can use the app and spend GPU money, so never bind them to 0.0.0.0.

Still needed for real generation: a rented GPU running ACE-Step 1.5
(ACE_STEP_BASE_URL, MUSIC_PROVIDER=ace_step); see apps/gpu/ and the README.
MSG
