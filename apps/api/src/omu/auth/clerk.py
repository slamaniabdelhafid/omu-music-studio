"""Clerk session-token verification (networkless after the JWKS is cached).

The web app sends the Clerk session JWT as `Authorization: Bearer <token>`. We verify the
RS256 signature against Clerk's JWKS, plus exp/nbf, issuer, and — when present — that the
token was minted for one of our own origins (`azp`).
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt

KeyResolver = Callable[[str], Any]  # token -> public key


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class ClerkClaims:
    user_id: str
    session_id: str | None


def frontend_api_from_publishable_key(publishable_key: str) -> str:
    """`pk_test_<base64("<frontend-api-host>$")>` -> `<frontend-api-host>`."""
    try:
        encoded = publishable_key.split("_", 2)[2]
        decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
    except (IndexError, ValueError) as exc:
        raise ValueError("CLERK_PUBLISHABLE_KEY is not a valid Clerk publishable key") from exc
    if not decoded.endswith("$"):
        raise ValueError("CLERK_PUBLISHABLE_KEY is not a valid Clerk publishable key")
    return decoded[:-1]


class ClerkVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        authorized_parties: list[str],
        key_resolver: KeyResolver,
        leeway_s: int = 5,
    ) -> None:
        self._issuer = issuer
        self._authorized_parties = set(authorized_parties)
        self._resolve_key = key_resolver
        self._leeway = leeway_s

    @classmethod
    def from_publishable_key(
        cls, publishable_key: str, authorized_parties: list[str], jwks_url: str = ""
    ) -> ClerkVerifier:
        host = frontend_api_from_publishable_key(publishable_key)
        client = jwt.PyJWKClient(jwks_url or f"https://{host}/.well-known/jwks.json", lifespan=3600)
        return cls(
            issuer=f"https://{host}",
            authorized_parties=authorized_parties,
            key_resolver=lambda token: client.get_signing_key_from_jwt(token).key,
        )

    def verify_sync(self, token: str) -> ClerkClaims:
        try:
            key = self._resolve_key(token)
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iat", "sub", "iss"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthError(f"invalid session token: {type(exc).__name__}") from exc
        azp = claims.get("azp")
        if azp is not None and azp not in self._authorized_parties:
            raise AuthError("session token was issued for another origin")
        return ClerkClaims(user_id=claims["sub"], session_id=claims.get("sid"))

    async def verify(self, token: str) -> ClerkClaims:
        # Key lookup may hit the network on a cold JWKS cache (sync urllib) — keep it off
        # the event loop.
        return await asyncio.to_thread(self.verify_sync, token)
