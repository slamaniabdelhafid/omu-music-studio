# The Studio bench

A local copy of OMU for measuring the Studio and taking screenshots, isolated from everything
real: it does not read `.env`, uses its own database (`omu_bench`), Redis database 5 and storage
folder, and every provider is a mock. Git Bash, from `apps/api`, with Docker's Postgres and Redis up.

1. Once: the database and a storage folder.

   ```
   docker compose -f ../../docker-compose.yml exec -T postgres psql -U omu -d postgres -c "CREATE DATABASE omu_bench"
   export BENCH_STORAGE="$HOME/omu-bench-storage"
   source scripts/bench/env.sh && python -m uv run alembic upgrade head
   export BENCH_OWNER=$(source scripts/bench/env.sh && python -m uv run python scripts/bench/seed.py owner)
   ```

2. The API (port 8100) and the worker, each in its own window (with `BENCH_OWNER` and
   `BENCH_STORAGE` exported): `bash scripts/bench/run.sh api`, `bash scripts/bench/run.sh worker`.

3. A song with real-length audio: create one with the mock pipeline, then give it a 2:10 song.

   ```
   curl -s -X POST http://127.0.0.1:8100/v1/songs -H "Content-Type: application/json" -d '{"input":{"prompt":"Late night synth pop"}}'
   python -m uv run python scripts/bench/make_song.py "$BENCH_STORAGE/../song130.wav"
   source scripts/bench/env.sh && python -m uv run python scripts/bench/seed.py swap SONG_ID "$BENCH_STORAGE/../song130.wav"
   ```

4. The web app against it (from `apps/web`): `NEXT_PUBLIC_API_URL=http://127.0.0.1:8100 npx next dev -p 3200`
   (or `npx next build` then `node .next/standalone/server.js` with `PORT=3200` for production).

5. Measure (from `apps/web`): `node scripts/bench-studio.mjs SONG_ID --mbps 8 --rtt 40`,
   `node scripts/screens.mjs SONG_ID OUT_DIR`, `node scripts/bundle-size.mjs SONG_ID`. They refuse
   a web app that isn't wired to the bench API.
