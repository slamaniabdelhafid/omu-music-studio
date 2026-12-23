# Bootstrap the OMU dev environment on Windows PowerShell. Same steps as setup.sh.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Test-Path .env)) { Copy-Item .env.example .env; "Created .env from .env.example" }
python -c @"
import pathlib, re, secrets
p = pathlib.Path('.env'); s = p.read_text(encoding='utf-8')
if re.search(r'(?m)^APP_SECRET_KEY=\s*$', s):
    s = re.sub(r'(?m)^APP_SECRET_KEY=\s*$', 'APP_SECRET_KEY=' + secrets.token_urlsafe(48), s)
    p.write_text(s, encoding='utf-8'); print('Generated APP_SECRET_KEY')
"@

docker compose up -d --wait postgres redis qdrant
if ($LASTEXITCODE -ne 0) { throw "docker compose failed - is Docker Desktop running?" }

Push-Location apps/api
python -m uv sync; if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
python -m uv run alembic upgrade head; if ($LASTEXITCODE -ne 0) { throw "migrations failed" }
Pop-Location
Push-Location apps/web; npm install; Pop-Location

@'
OMU dev stack ready. Everything binds to loopback (this machine only).
  API:    cd apps/api; python -m uv run uvicorn omu.main:create_app --factory --reload --host 127.0.0.1
  Worker: cd apps/api; python -m uv run arq omu.worker.main.WorkerSettings
  Web:    cd apps/web; npm run dev        (binds localhost; open http://localhost:3000)

PERSONAL_MODE=true (the default) means no login and no credits: anyone who can reach
these ports can use the app and spend GPU money, so never bind them to 0.0.0.0.
Real generation still needs a rented GPU (ACE_STEP_BASE_URL). See README.md.
'@
