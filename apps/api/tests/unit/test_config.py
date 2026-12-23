import pytest

from omu.config import AppEnv, ConfigError, Settings

SECRET = "x" * 40


def make(**overrides: object) -> Settings:
    # _env_file=None isolates tests from the developer's real .env
    return Settings(_env_file=None, app_secret_key=SECRET, **overrides)  # type: ignore[arg-type]


def test_development_allows_mocks() -> None:
    make(app_env=AppEnv.DEVELOPMENT).validate_for_environment()


def test_production_rejects_mock_providers() -> None:
    with pytest.raises(ConfigError, match="mock providers are not allowed in production"):
        make(app_env=AppEnv.PRODUCTION, cors_origins=["https://omu.app"]).validate_for_environment()


def test_production_rejects_localhost_cors() -> None:
    with pytest.raises(ConfigError, match="CORS_ORIGINS"):
        make(app_env=AppEnv.PRODUCTION).validate_for_environment()


def test_missing_secret_rejected_everywhere() -> None:
    with pytest.raises(ConfigError, match="APP_SECRET_KEY"):
        Settings(_env_file=None, app_secret_key="").validate_for_environment()  # type: ignore[call-arg]


def test_real_llm_requires_explicit_model() -> None:
    with pytest.raises(ConfigError, match="LLM_MODEL"):
        make(llm_provider="anthropic").validate_for_environment()


def test_real_llm_requires_a_key() -> None:
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY is required"):
        make(llm_provider="anthropic", llm_model="deepseek-flash").validate_for_environment()


REAL_PROVIDERS: dict[str, object] = {
    "llm_provider": "anthropic",
    "llm_model": "some-model",
    "anthropic_api_key": "k",
    "music_provider": "ace_step",
    "ace_step_base_url": "https://gpu.example",
    "ace_step_api_key": "a" * 40,
    "storage_provider": "local",
    "separation_provider": "demucs",
    "stt_provider": "faster_whisper",
    "embeddings_provider": "voyage",
    "voyage_api_key": "v",
    "vector_provider": "qdrant",
    "audio_dsp_provider": "native",
}
CLERK_KEYS: dict[str, object] = {"clerk_secret_key": "sk", "clerk_publishable_key": "pk_test_x"}
STRIPE_KEYS: dict[str, object] = {
    "stripe_secret_key": "sk",
    "stripe_webhook_secret": "whsec",
    "stripe_price_id_pro": "price_pro",
    "stripe_price_id_studio": "price_studio",
}
PROD: dict[str, object] = {
    "app_env": AppEnv.PRODUCTION,
    "cors_origins": ["https://omu.app"],
    "sentry_dsn": "https://example@sentry.io/1",
}


def test_production_has_no_allowed_storage_until_the_saas_phase() -> None:
    """S3/R2 was dropped for the personal phase (D-053) and local files are refused in
    production, so a fully configured production config fails on storage, and only on it."""
    with pytest.raises(ConfigError) as err:
        make(
            **PROD, **REAL_PROVIDERS, **CLERK_KEYS, **STRIPE_KEYS, personal_mode=False
        ).validate_for_environment()
    problems = [line for line in str(err.value).splitlines() if line.strip().startswith("- ")]
    assert problems == [
        "  - STORAGE_PROVIDER=local is not allowed in production",
        "  - STORAGE_PROVIDER=local requires PERSONAL_MODE=true",
    ]


def test_local_storage_needs_personal_mode_and_refuses_production() -> None:
    make(storage_provider="local").validate_for_environment()  # personal mode, development
    with pytest.raises(ConfigError, match="requires PERSONAL_MODE=true"):
        make(
            storage_provider="local", personal_mode=False, auth_mode_setting="clerk"
        ).validate_for_environment()
    with pytest.raises(ConfigError, match="STORAGE_PROVIDER=local is not allowed in production"):
        make(app_env=AppEnv.PRODUCTION, storage_provider="local").validate_for_environment()


# --- Personal mode and auth mode (D-040, D-041) ---


def test_auth_mode_follows_personal_mode_unless_set() -> None:
    assert make().auth_mode == "local"
    assert make(personal_mode=False).auth_mode == "clerk"
    assert make(auth_mode_setting="clerk").auth_mode == "clerk"


def test_local_auth_refused_in_production() -> None:
    with pytest.raises(ConfigError, match=r"AUTH_MODE=local .* not allowed in production"):
        make(**PROD, **REAL_PROVIDERS, auth_mode_setting="local").validate_for_environment()


def test_local_auth_refused_without_personal_mode() -> None:
    with pytest.raises(ConfigError, match="AUTH_MODE=local requires PERSONAL_MODE=true"):
        make(personal_mode=False, auth_mode_setting="local").validate_for_environment()


def test_local_auth_requires_loopback_cors() -> None:
    make(cors_origins=["http://localhost:3000", "http://127.0.0.1:3000"]).validate_for_environment()
    with pytest.raises(ConfigError, match="loopback origins only"):
        make(cors_origins=["http://192.168.1.20:3000"]).validate_for_environment()


def test_personal_production_needs_no_stripe_keys_but_still_refuses_mocks() -> None:
    personal_clerk = {**PROD, **CLERK_KEYS, "auth_mode_setting": "clerk"}
    # Only storage stands in the way: there is no production storage in this phase (D-053).
    with pytest.raises(ConfigError) as err:
        make(**personal_clerk, **REAL_PROVIDERS).validate_for_environment()
    assert "STRIPE" not in str(err.value)
    problems = [line for line in str(err.value).splitlines() if line.strip().startswith("- ")]
    assert problems == ["  - STORAGE_PROVIDER=local is not allowed in production"]
    with pytest.raises(ConfigError, match="mock providers are not allowed in production"):
        make(**personal_clerk).validate_for_environment()


def test_saas_production_still_requires_stripe_and_clerk_keys() -> None:
    with pytest.raises(ConfigError) as exc:
        make(**PROD, **REAL_PROVIDERS, personal_mode=False).validate_for_environment()
    for key in (
        "CLERK_SECRET_KEY",
        "STRIPE_SECRET_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "STRIPE_PRICE_ID_PRO",
    ):
        assert key in str(exc.value)


def test_voyage_embeddings_need_a_key() -> None:
    with pytest.raises(ConfigError, match="VOYAGE_API_KEY is required"):
        make(embeddings_provider="voyage").validate_for_environment()
    make(embeddings_provider="local", vector_provider="qdrant").validate_for_environment()
