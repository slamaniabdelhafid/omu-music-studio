"""Application settings.

All configuration comes from environment variables (or the repo-root `.env` in dev).
`Settings.validate_for_environment()` enforces the project rule that production must
fail loudly at startup if any provider is still set to a mock.
"""

from __future__ import annotations

import ipaddress
import os
import uuid
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Final, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# apps/api/src/omu/config.py -> repo root is 4 levels up
_REPO_ROOT = Path(__file__).resolve().parents[4]


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


MOCK: Final = "mock"
AuthMode = Literal["clerk", "local"]
_LOOPBACK_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})


def is_loopback_origin(origin: str) -> bool:
    return urlsplit(origin).hostname in _LOOPBACK_HOSTS


def is_loopback_host(host: str) -> bool:
    """A bind address that only this machine can reach: localhost, 127.0.0.0/8 or ::1.
    0.0.0.0, :: and any other name or address are not."""
    host = host.strip().strip("[]")
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ConfigError(RuntimeError):
    """Raised at startup when configuration is unsafe for the current environment."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # OMU_NO_DOTENV=1 ignores .env files entirely: the local bench (D-127) must never pick up
        # a key, pod id or database from the owner's .env.
        env_file=None if os.environ.get("OMU_NO_DOTENV") == "1" else (_REPO_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # `KEY=` in .env means "use the default", not ""
        populate_by_name=True,  # AUTH_MODE is aliased (see auth_mode_setting)
    )

    app_env: AppEnv = AppEnv.DEVELOPMENT
    app_secret_key: SecretStr = SecretStr("")
    log_level: str = "INFO"
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )

    # --- Personal-use phase (OMU_CHANGES.md §1, D-040/D-041) ---
    # Billing and credits off; the billing code stays for the SaaS phase.
    personal_mode: bool = True
    # "local" = no login, one built-in owner (personal mode only, never production).
    # Unset resolves from personal_mode; read it through `auth_mode`, not this field.
    auth_mode_setting: AuthMode | None = Field(default=None, alias="AUTH_MODE")
    # Local mode acts as this workspace's owner instead of provisioning a new one.
    local_owner_workspace_id: uuid.UUID | None = None

    # --- Infra ---
    database_url: str = "postgresql+asyncpg://omu:omu@localhost:5433/omu"
    redis_url: str = "redis://localhost:6380/0"
    qdrant_url: str = "http://localhost:6333"

    # --- Provider selection (mock is dev-only; see validate_for_environment) ---
    llm_provider: Literal["mock", "anthropic"] = MOCK
    music_provider: Literal["mock", "ace_step"] = MOCK
    # "local" = files on this machine (personal mode only; production refuses it). S3/R2 is
    # the SaaS phase's job: the ObjectStorage interface stays for it (D-053).
    storage_provider: Literal["mock", "local"] = MOCK
    separation_provider: Literal["mock", "demucs"] = MOCK
    # Development only (D-129): show the mock separator's stems as Studio tracks. Off, a song
    # with mock stems opens with the Original mix as its one playing track.
    studio_mock_stem_tracks: bool = False
    stt_provider: Literal["mock", "faster_whisper"] = MOCK
    embeddings_provider: Literal["mock", "voyage", "local"] = MOCK
    vector_provider: Literal["mock", "qdrant"] = MOCK
    audio_dsp_provider: Literal["mock", "native"] = MOCK  # analysis + mix/master processing
    # Singing the vocal in the owner's voice (D-162). off: unavailable (a song asking for it
    # fails at stage 8, never quietly in the AI voice). mock: development only. gpu: the GPU
    # service's voice jobs. Not in `providers`: off is a real, allowed production value.
    voice_provider: Literal["off", "mock", "gpu"] = "off"

    # --- LLM (DeepSeek via its Anthropic-compatible endpoint for v1) ---
    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_base_url: str | None = None
    llm_model: str = ""  # confirm current id in provider docs; no silent default
    llm_timeout_s: float = Field(default=60.0, gt=0, le=600)  # per request; the SDK retries twice

    # --- Other providers ---
    voyage_api_key: SecretStr = SecretStr("")
    voyage_model: str = "voyage-3"
    # EMBEDDINGS_PROVIDER=local: fastembed on this PC (D-056); the model is downloaded once here.
    local_embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: Path = _REPO_ROOT / "data" / "models" / "fastembed"
    # VECTOR_PROVIDER=qdrant: one collection per embedder and dimension under this prefix.
    qdrant_collection_prefix: str = "omu_style_memory"
    # The omu-gpu service on the rented GPU (D-058): ACE-Step generation, Demucs separation and
    # faster-whisper transcription all go through it. The key is a RunPod Secret on the pod.
    ace_step_base_url: str = ""
    ace_step_api_key: SecretStr = SecretStr("")
    # The owner's choice, as REQUESTED: the pod most likely ran the 2B turbo, its only loaded
    # model (D-144); unverified until the model check (docs/MODEL_CHECK.md).
    # What the pod loads (S1 2026-12-12, D-168): ACE-Step starts acestep-v15-turbo (2B) and
    # ignores the name; XL needs its own download and start setting (not this week).
    acestep_dit_model: str = "acestep-v15-turbo"
    acestep_use_lm: bool = True  # the 1.7B LM ("thinking") on the GPU host
    # ACE-Step's own CoT switches (D-142). Unset = not sent: ACE-Step's default (both on) applies.
    # false asks its 5 Hz LM not to rewrite our caption / not to detect the vocal language itself.
    acestep_cot_caption: bool | None = None
    acestep_cot_language: bool | None = None
    # Send the blueprint's time signature as ACE-Step's own field (D-142). Off by default because at
    # the pinned commit it changes more than the metre: with bpm, key, duration AND time signature
    # all given, ACE-Step skips its CoT step, so its LM no longer rewrites the caption or detects
    # the language, and an unset vocal_language then means English.
    acestep_send_time_signature: bool = False
    # Strip Arabic vowel marks from the lyrics ACE-Step receives (D-142); stored lyrics are kept.
    # Based on a community report, UNVERIFIED.
    acestep_strip_arabic_diacritics: bool = False
    # Send a <=30 s excerpt of the first reference track to ACE-Step as reference_audio (D-145).
    # Off: references are commercial songs, so this is the owner's call; and it's untested on a pod.
    acestep_use_reference_audio: bool = False
    gpu_max_in_flight: int = Field(default=2, ge=1, le=8)  # jobs a process sends at once
    gpu_job_timeout_s: float = Field(default=600.0, gt=0)  # per GPU job, queue time included
    gpu_poll_s: float = Field(default=3.0, gt=0)
    # Where GPU outputs land, verified from disk, before the host may delete its copy (D-060).
    gpu_spool_dir: Path = _REPO_ROOT / "data" / "gpu-spool"

    # --- The rented pod and the spend cap (D-059) ---
    runpod_api_key: SecretStr = SecretStr("")  # needs permission to read, start and stop pods
    runpod_pod_id: str = ""
    spend_cap_usd: float = Field(default=20.0, ge=0)  # the owner's Phase 3 maximum
    spend_ask_usd: float = Field(default=15.0, ge=0)  # stop and ask the owner from here
    spend_extra_usd: float = Field(default=0.0, ge=0)  # spend made outside the app (evaluations)
    # The server's idle stop after this session's first song (D-115: 30, adjustable per session).
    gpu_idle_stop_minutes: int = Field(default=30, ge=1)
    # Until this session's first song has finished, the idle stop waits this long instead (or the
    # idle stop above, if longer): with no network volume every session re-downloads its models
    # (about 13 minutes). Per session, so it applies again in every new session (D-115).
    gpu_setup_idle_minutes: int = Field(default=45, ge=1)
    gpu_max_session_minutes: int = Field(default=180, ge=5)
    # At the session cap, a song that is RUNNING (not just queued) may finish for this long; the
    # budget stop never waits (D-115, Q1).
    gpu_session_cap_grace_minutes: int = Field(default=15, ge=0)
    # The guard's stops TERMINATE the pod instead of stopping it (D-115, 5a). Without a network
    # volume a stopped pod has lost its models anyway. Off by default; the session turns it on.
    gpu_guard_terminate: bool = False
    # The owner's money limit for this one session (D-116): the guard terminates (or stops) the
    # pod when the session's cost plus one more check interval would reach it, even mid-song,
    # like the budget cap. Written by `gpu.py session start`, removed by `session end`.
    gpu_session_limit_usd: float | None = Field(default=None, gt=0)
    gpu_guard_interval_minutes: int = Field(default=5, ge=1, le=30)
    # Network volumes are recorded with `gpu.py volume` (D-065); this is the default rate for
    # a new one (RunPod's pricing page, 2026-10-18).
    network_volume_usd_per_gb_month: float = Field(default=0.07, ge=0)
    # What RunPod charges per hour for a stopped (not terminated) pod. Unset = unknown: OMU
    # reports the stopped time instead of assuming it's free. Take it from RunPod's billing page.
    stopped_pod_usd_per_hour: float | None = Field(default=None, ge=0)

    # Whether this machine's worker runs the pod's idle and budget guard (D-067). Only the
    # server's worker manages the pod; the PC sets it false. True when unset, so a machine
    # never silently loses the protection; `gpu.py start` refuses while it is false.
    gpu_guard_enabled: bool = True

    @property
    def runpod_configured(self) -> bool:
        return bool(self.runpod_api_key.get_secret_value() and self.runpod_pod_id)

    @property
    def gpu_guard_scheduled(self) -> bool:
        """The worker schedules the guard: it is enabled here and there is a pod to guard."""
        return self.gpu_guard_enabled and self.runpod_configured

    # --- Auth / billing ---
    clerk_secret_key: SecretStr = SecretStr("")
    clerk_publishable_key: str = ""
    clerk_jwks_url: str = ""
    stripe_secret_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    stripe_price_id_pro: str = ""
    stripe_price_id_studio: str = ""

    # --- Observability ---
    sentry_dsn: str = ""

    # --- Local storage (STORAGE_PROVIDER=local, or mock in tests and dev) ---
    local_storage_dir: Path = _REPO_ROOT / "data" / "storage"
    # Writes are refused when they would leave less than this free on the storage disk.
    local_storage_min_free_gb: float = Field(default=5.0, ge=0)
    api_public_url: str = "http://localhost:8000"
    # Where `python -m omu.serve` binds the API (the server's systemd unit uses it). With
    # AUTH_MODE=local only a loopback address is accepted (D-068).
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    web_app_url: str = "http://localhost:3000"  # Stripe return URLs
    # Days a past_due subscription keeps its paid plan (D-028). Keep <= Stripe's retry window
    # (Billing settings); exhausting Stripe retries ends grace early anyway (status change).
    billing_grace_days: int = Field(default=7, ge=0, le=7)

    # --- Pipeline ---
    candidates_per_generation: int = Field(default=3, ge=1, le=8)
    # A proposed pass mark for the critic's overall score (D-143). Unset = off. When set, the
    # critic output records whether the best take is below it; nothing is re-rolled yet.
    critic_pass_mark: float | None = Field(default=None, ge=0, le=10)
    # Songs the worker runs at once. 1 on the owner's 7.8 GB PC (D-061); each running song holds
    # its takes' audio in memory and, with native DSP, librosa/numba and the analysis buffers.
    worker_max_jobs: int = Field(default=1, ge=1, le=8)
    generation_job_timeout_s: int = Field(default=1800, ge=60)  # GPU runs can be slow

    @property
    def auth_mode(self) -> AuthMode:
        if self.auth_mode_setting is not None:
            return self.auth_mode_setting
        return "local" if self.personal_mode else "clerk"

    @property
    def providers(self) -> dict[str, str]:
        return {
            "llm": self.llm_provider,
            "music": self.music_provider,
            "storage": self.storage_provider,
            "separation": self.separation_provider,
            "stt": self.stt_provider,
            "embeddings": self.embeddings_provider,
            "vector": self.vector_provider,
            "audio_dsp": self.audio_dsp_provider,
        }

    def check_bind_host(self, host: str) -> None:
        """Refuse to serve local auth (no login, D-041) on an address other machines can reach.
        The server is reached through an SSH tunnel, so loopback is all it needs (D-068)."""
        if self.auth_mode == "local" and not is_loopback_host(host):
            raise ConfigError(
                f"AUTH_MODE=local has no login, so the API must bind to a loopback address "
                f"(127.0.0.1, ::1 or localhost), not {host!r}. Use --host 127.0.0.1 (or "
                "API_HOST=127.0.0.1) and reach it through an SSH tunnel, or use AUTH_MODE=clerk."
            )

    def validate_for_environment(self) -> None:
        """Raise ConfigError if this config is unsafe for `app_env`."""
        errors: list[str] = []
        if len(self.app_secret_key.get_secret_value()) < 32:
            errors.append("APP_SECRET_KEY must be set to a random value of at least 32 chars")

        if self.auth_mode == "local":
            if self.app_env is AppEnv.PRODUCTION:
                errors.append("AUTH_MODE=local (no login) is not allowed in production")
            if not self.personal_mode:
                errors.append("AUTH_MODE=local requires PERSONAL_MODE=true")
            if not all(is_loopback_origin(o) for o in self.cors_origins):
                errors.append("AUTH_MODE=local requires CORS_ORIGINS to be loopback origins only")

        if self.storage_provider == "local":
            if self.app_env is AppEnv.PRODUCTION:
                errors.append("STORAGE_PROVIDER=local is not allowed in production")
            if not self.personal_mode:
                errors.append("STORAGE_PROVIDER=local requires PERSONAL_MODE=true")

        if self.app_env is AppEnv.PRODUCTION:
            mocked = [name for name, value in self.providers.items() if value == MOCK]
            if mocked:
                errors.append(f"mock providers are not allowed in production: {mocked}")
            if self.voice_provider == MOCK:
                errors.append("VOICE_PROVIDER=mock is not allowed in production (use off or gpu)")
            if self.embeddings_provider == "local":
                errors.append("local embeddings are dev-only; use voyage in production")
            if any("localhost" in o or "127.0.0.1" in o for o in self.cors_origins):
                errors.append("CORS_ORIGINS must not include localhost in production")
            required = {"SENTRY_DSN": self.sentry_dsn}
            if self.auth_mode == "clerk":
                required["CLERK_SECRET_KEY"] = self.clerk_secret_key.get_secret_value()
                required["CLERK_PUBLISHABLE_KEY"] = self.clerk_publishable_key
            if not self.personal_mode:  # billing is mounted only outside personal mode
                required["STRIPE_SECRET_KEY"] = self.stripe_secret_key.get_secret_value()
                required["STRIPE_WEBHOOK_SECRET"] = self.stripe_webhook_secret.get_secret_value()
                required["STRIPE_PRICE_ID_PRO"] = self.stripe_price_id_pro
                required["STRIPE_PRICE_ID_STUDIO"] = self.stripe_price_id_studio
            errors += [f"{k} is required in production" for k, v in required.items() if not v]

        if self.embeddings_provider == "voyage" and not self.voyage_api_key.get_secret_value():
            errors.append("VOYAGE_API_KEY is required when EMBEDDINGS_PROVIDER=voyage")

        if self.llm_provider == "anthropic":
            if not self.llm_model:
                errors.append("LLM_MODEL must be set explicitly when LLM_PROVIDER=anthropic")
            if not self.anthropic_api_key.get_secret_value():
                errors.append("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
        uses_gpu = [
            name
            for name, on in (
                ("MUSIC_PROVIDER=ace_step", self.music_provider == "ace_step"),
                ("SEPARATION_PROVIDER=demucs", self.separation_provider == "demucs"),
                ("STT_PROVIDER=faster_whisper", self.stt_provider == "faster_whisper"),
                ("VOICE_PROVIDER=gpu", self.voice_provider == "gpu"),
            )
            if on
        ]
        if uses_gpu:
            needs = ", ".join(uses_gpu)
            if not self.ace_step_base_url:
                errors.append(f"ACE_STEP_BASE_URL (the GPU service) is required for {needs}")
            elif not (
                self.ace_step_base_url.startswith("https://")
                or is_loopback_origin(self.ace_step_base_url)
            ):
                errors.append("ACE_STEP_BASE_URL must be https:// (the key travels with it)")
            if len(self.ace_step_api_key.get_secret_value()) < 32:
                errors.append(f"ACE_STEP_API_KEY (32+ random chars) is required for {needs}")

        if errors:
            raise ConfigError("Invalid configuration:\n  - " + "\n  - ".join(errors))


@lru_cache
def get_settings() -> Settings:
    return Settings()
