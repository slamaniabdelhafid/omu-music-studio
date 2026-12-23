"""Point every test at an isolated `omu_test` database before any settings are cached."""

import os

from omu.config import AppEnv, Settings, get_settings

_base = Settings()  # reads env / .env without touching the lru_cache
_db, _, _ = _base.database_url.rpartition("/")
os.environ["DATABASE_URL"] = f"{_db}/omu_test"
os.environ["APP_ENV"] = AppEnv.TEST.value
os.environ.setdefault("APP_SECRET_KEY", "test-secret-" + "x" * 40)
get_settings.cache_clear()
