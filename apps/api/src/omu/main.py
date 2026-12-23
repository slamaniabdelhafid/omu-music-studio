"""FastAPI application factory."""

from __future__ import annotations

import ipaddress
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from omu.api.routes import (
    billing,
    client_errors,
    edits,
    files,
    gpu,
    health,
    ideas,
    library,
    me,
    songs,
    storage,
    studio,
    voices,
)
from omu.auth.clerk import ClerkVerifier
from omu.auth.principal import LocalOwnerMissing, load_workspace_owner
from omu.billing.stripe_gateway import RealStripeGateway, StripeGateway
from omu.config import Settings, get_settings
from omu.db.session import get_engine, get_sessionmaker
from omu.observability import (
    configure_logging,
    configure_sentry,
    get_logger,
    warn_if_local_auth,
)
from omu.providers.llm import LLMError
from omu.providers.registry import Providers, build_providers
from omu.worker.queue import ArqJobQueue, JobQueue


def cli_bind_host(argv: Sequence[str], environ: Mapping[str, str]) -> str | None:
    """The address the uvicorn command line binds to, if this process was started by it:
    `--host X`, `--host=X` or UVICORN_HOST. None when it can't be told (tests, other servers);
    uvicorn's own default is 127.0.0.1."""
    if not argv or "uvicorn" not in Path(argv[0]).name.lower():
        return environ.get("UVICORN_HOST")
    host = environ.get("UVICORN_HOST")
    for i, arg in enumerate(argv):
        if arg == "--host" and i + 1 < len(argv):
            host = argv[i + 1]
        elif arg.startswith("--host="):
            host = arg.split("=", 1)[1]
    return host


def _is_loopback(host: str | None) -> bool:
    try:
        return host is not None and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def _check_local_owner(settings: Settings) -> None:
    """Refuse to start if LOCAL_OWNER_WORKSPACE_ID points nowhere, rather than quietly
    serving a different (new) workspace."""
    if settings.auth_mode != "local" or settings.local_owner_workspace_id is None:
        return
    async with get_sessionmaker()() as s:
        owner = await load_workspace_owner(
            s, settings.local_owner_workspace_id, charges_credits=False
        )
    if owner is None:
        raise LocalOwnerMissing(
            f"LOCAL_OWNER_WORKSPACE_ID={settings.local_owner_workspace_id} doesn't exist "
            "or has no owner; fix it or leave it blank"
        )


def create_app(
    settings: Settings | None = None,
    *,
    providers: Providers | None = None,
    verifier: ClerkVerifier | None = None,
    job_queue: JobQueue | None = None,
    stripe_gateway: StripeGateway | None = None,
) -> FastAPI:
    """Build the app. Tests inject providers/verifier/queue/Stripe; production builds them from
    settings (and fails loudly if any of them can't be built)."""
    settings = settings or get_settings()
    settings.validate_for_environment()  # fail loudly before serving anything
    if (host := cli_bind_host(sys.argv, os.environ)) is not None:
        settings.check_bind_host(host)  # local auth on a public address: refuse (D-068)
    configure_logging(settings)
    configure_sentry(settings, component="api")
    warn_if_local_auth(settings, component="api")
    log = get_logger(__name__)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await _check_local_owner(settings)
        pool = None
        if job_queue is None:
            pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
            app.state.job_queue = ArqJobQueue(pool)
        log.info(
            "api.startup",
            env=settings.app_env.value,
            providers=settings.providers,
            personal_mode=settings.personal_mode,
            auth_mode=settings.auth_mode,
        )
        yield
        if pool is not None:
            await pool.aclose()
        await get_engine().dispose()
        log.info("api.shutdown")

    app = FastAPI(title="OMU API", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings

    @app.exception_handler(LLMError)
    async def llm_failed(_request: Request, exc: LLMError) -> JSONResponse:
        # A language-model failure in a request (chat router, regeneration router) is the
        # provider's problem, not a bug: 502 with what went wrong, never a bare 500 (D-083).
        # Requests that call the LLM write nothing before it answers, so nothing changed.
        log.warning("api.llm_failed", error=str(exc))
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={
                "detail": f"The language model couldn't answer ({exc}). Nothing was changed.",
                "code": "llm_failed",
            },
        )

    app.state.providers = providers or build_providers(settings)
    app.state.job_queue = job_queue
    app.state.verifier = verifier or (
        ClerkVerifier.from_publishable_key(
            settings.clerk_publishable_key, settings.cors_origins, settings.clerk_jwks_url
        )
        if settings.clerk_publishable_key and settings.auth_mode == "clerk"
        else None
    )
    stripe_key = settings.stripe_secret_key.get_secret_value()
    billing_on = not settings.personal_mode  # personal mode: no billing routes or webhook (D-040)
    app.state.stripe = stripe_gateway or (
        RealStripeGateway(stripe_key) if stripe_key and billing_on else None
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    if settings.auth_mode == "local":
        # Defence in depth for "no login" (D-041): even if someone binds 0.0.0.0, only this
        # machine is served. Added last, so it runs first.
        @app.middleware("http")
        async def loopback_only(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            host = request.client.host if request.client else None
            if not _is_loopback(host):
                log.warning("auth.local_mode.non_loopback_refused", client=host)
                return JSONResponse(
                    {"detail": "local mode serves this machine only"},
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            return await call_next(request)

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(songs.router)
    app.include_router(library.router)
    app.include_router(storage.router)
    app.include_router(gpu.router)
    app.include_router(edits.router)
    app.include_router(ideas.router)
    app.include_router(voices.router)
    app.include_router(studio.router)
    app.include_router(client_errors.router)
    if billing_on:
        app.include_router(billing.router)
    if settings.storage_provider in ("mock", "local"):  # files live on this machine
        app.include_router(files.router)
    return app
