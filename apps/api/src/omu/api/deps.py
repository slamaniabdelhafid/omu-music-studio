"""FastAPI dependencies: settings, DB session, providers, job queue, authenticated principal."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from omu.auth.clerk import AuthError, ClerkVerifier
from omu.auth.principal import (
    LocalOwnerMissing,
    Principal,
    resolve_local_owner,
    resolve_principal,
)
from omu.config import Settings
from omu.db.session import get_session
from omu.providers.registry import Providers
from omu.worker.queue import JobQueue

_bearer = HTTPBearer(auto_error=False)


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_providers(request: Request) -> Providers:
    providers: Providers = request.app.state.providers
    return providers


def get_job_queue(request: Request) -> JobQueue:
    queue: JobQueue = request.app.state.job_queue
    return queue


def get_verifier(request: Request) -> ClerkVerifier:
    verifier: ClerkVerifier | None = request.app.state.verifier
    if verifier is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "auth is not configured")
    return verifier


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


async def get_principal(
    request: Request,
    session: SessionDep,
    settings: Annotated[Settings, Depends(get_settings_dep)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if settings.auth_mode == "local":
        # No login (D-041): every request is the one owner; any token sent is ignored.
        try:
            return await resolve_local_owner(
                session,
                workspace_id=settings.local_owner_workspace_id,
                personal_mode=settings.personal_mode,
            )
        except LocalOwnerMissing as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

    verifier = get_verifier(request)
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "not authenticated", {"WWW-Authenticate": "Bearer"}
    )
    if credentials is None:
        raise unauthorized
    try:
        claims = await verifier.verify(credentials.credentials)
    except AuthError as exc:
        raise unauthorized from exc
    return await resolve_principal(session, claims, personal_mode=settings.personal_mode)


PrincipalDep = Annotated[Principal, Depends(get_principal)]
ProvidersDep = Annotated[Providers, Depends(get_providers)]
JobQueueDep = Annotated[JobQueue, Depends(get_job_queue)]


async def require_admin(principal: PrincipalDep) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status.HTTP_404_NOT_FOUND)  # don't reveal admin routes exist
    return principal
