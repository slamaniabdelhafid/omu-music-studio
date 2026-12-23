"""Structured logging (structlog) and error tracking (Sentry), shared by API and worker."""

from __future__ import annotations

import logging
import sys

import sentry_sdk
import structlog

from omu.config import AppEnv, Settings


def configure_logging(settings: Settings) -> None:
    level = logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
    renderer: structlog.types.Processor = (
        structlog.dev.ConsoleRenderer()
        if settings.app_env is AppEnv.DEVELOPMENT
        else structlog.processors.JSONRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )


def configure_sentry(settings: Settings, component: str) -> None:
    if not settings.sentry_dsn or settings.app_env is AppEnv.TEST:
        return
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env.value,
        traces_sample_rate=0.1 if settings.app_env is AppEnv.PRODUCTION else 1.0,
        send_default_pii=False,
    )
    sentry_sdk.set_tag("component", component)


LOCAL_AUTH_WARNING = (
    "AUTH_MODE=local: no login. Anyone who can reach this API's port can use the app and "
    "spend GPU money. Keep it bound to 127.0.0.1."
)


def warn_if_local_auth(settings: Settings, component: str) -> None:
    """Say loudly that local auth is on: a log event plus a plain banner on stderr, so it
    shows even when logs are JSON or filtered (D-041)."""
    if settings.auth_mode != "local":
        return
    get_logger(__name__).warning("auth.local_mode", component=component, detail=LOCAL_AUTH_WARNING)
    banner = f"*** WARNING ({component}): {LOCAL_AUTH_WARNING} ***"
    print(f"\n{banner}\n", file=sys.stderr, flush=True)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)  # type: ignore[no-any-return]
