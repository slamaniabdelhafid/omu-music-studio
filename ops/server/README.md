# ops/server: OMU's small server

Everything except the GPU pod runs on one Ubuntu 24.04 server, reached only over SSH
(placeholders such as `<SERVER_ADMIN_ALIAS>`: see [../README.md](../README.md)).

| File | Runs as | What |
|---|---|---|
| `bootstrap.sh` | root, by the owner | users, SSH hardening, ufw, updates, swap, Docker, Node, uv, infra, keys |
| `ops.sh` | omu (forced command) | `status`, `deploy`, `backup-now`, `logs <unit>`, `restart <unit>`; nothing else |
| `deploy.sh` | omu | backup, fast-forward, build, restart, health check, roll back on failure |
| `services.sh` | omu | install, restart and report the systemd user units in `units/` |
| `backup.sh` / `restore.sh` | omu | Postgres dump (+ storage archive), checksums; restore that never overwrites |
| `prune-backups.sh` | omu | list old backups; deletes only with `--apply` and a typed "delete" |
| `omu-tunnel.ps1` | the owner's PC | `omu-tunnel`: forwards 3000 and 8000 to the server |

`bootstrap.sh` copies these scripts to `/usr/local/lib/omu`, owned by root, so code pushed to the
repo cannot change the forced command or the deploy steps; after reviewing a change here, the owner
re-installs them with `sudo /srv/omu/ops/server/bootstrap.sh --scripts-only`.

Tests (plain bash, no bats): `bash ops/server/tests/run.sh`. The backup/restore test needs a
Postgres server and client and runs in CI (`ops` job, `OMU_REQUIRE_PG=1`); it is skipped elsewhere.
Lint: `shellcheck -x -P SCRIPTDIR ops/server/*.sh ops/server/tests/*.sh` (CI; on the PC through
`python -m uv tool run --from shellcheck-py shellcheck ...`).
