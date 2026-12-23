# The Studio bench (D-127): an isolated local API on port 8100 for measurements and screenshots.
# .env is NOT read (OMU_NO_DOTENV=1): no key, pod id, database or storage from it can reach the
# bench. Its own database (omu_bench), Redis database 5, its own storage folder, every provider a
# mock, the GPU guard off, Sentry off (APP_ENV=test). See scripts/bench/README.md.
export OMU_NO_DOTENV=1
export DATABASE_URL="postgresql+asyncpg://omu:omu@127.0.0.1:5433/omu_bench"
export REDIS_URL="redis://127.0.0.1:6380/5"
export QDRANT_URL="http://127.0.0.1:6333"
export LOCAL_STORAGE_DIR="${BENCH_STORAGE:-$HOME/omu-bench-storage}"
export STORAGE_PROVIDER=local
export LLM_PROVIDER=mock MUSIC_PROVIDER=mock SEPARATION_PROVIDER=mock STT_PROVIDER=mock
export EMBEDDINGS_PROVIDER=mock VECTOR_PROVIDER=mock AUDIO_DSP_PROVIDER=mock
export GPU_GUARD_ENABLED=false PERSONAL_MODE=true AUTH_MODE=local
# APP_ENV=test keeps Sentry off; the owner id comes from `seed.py owner` (BENCH_OWNER).
export APP_ENV=test
if [ -n "${BENCH_OWNER:-}" ]; then export LOCAL_OWNER_WORKSPACE_ID="$BENCH_OWNER"; fi
# A fixed, bench-only signing secret: it signs local file links on this PC, nothing else.
export APP_SECRET_KEY="omu-bench-only-secret-not-for-any-real-server-000000"
export API_PUBLIC_URL="http://127.0.0.1:8100"
export CORS_ORIGINS='["http://localhost:3200","http://127.0.0.1:3200"]'
