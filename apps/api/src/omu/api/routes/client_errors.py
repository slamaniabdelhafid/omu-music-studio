"""Errors the web app caught (D-131): a page's error boundary or an uncaught browser error reports
here, so it lands in the API log next to the requests that led to it. Nothing is stored; the
fields are cut short, and one workspace can log at most `PER_MINUTE` a minute."""

from __future__ import annotations

import time
from collections import deque

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field

from omu.api.deps import PrincipalDep
from omu.observability import get_logger

router = APIRouter(prefix="/v1", tags=["client-errors"])
log = get_logger(__name__)

PER_MINUTE = 30
_recent: dict[str, deque[float]] = {}


class ClientErrorIn(BaseModel):
    message: str = Field(max_length=2000)
    where: str = Field(default="", max_length=300)  # the page path
    kind: str = Field(default="render", max_length=40)  # render | uncaught | rejection
    stack: str = Field(default="", max_length=4000)
    digest: str | None = Field(default=None, max_length=100)


@router.post("/client-errors", status_code=status.HTTP_204_NO_CONTENT)
async def client_error(body: ClientErrorIn, principal: PrincipalDep) -> Response:
    key = str(principal.workspace_id)
    now = time.monotonic()
    q = _recent.setdefault(key, deque())
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) < PER_MINUTE:
        q.append(now)
        log.warning(
            "client_error",
            kind=body.kind,
            where=body.where,
            message=body.message[:500],
            stack=body.stack[:1500],
            digest=body.digest,
            workspace_id=key,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
