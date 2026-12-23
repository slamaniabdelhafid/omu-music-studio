"""API-key auth for everything except /health, with a lockout after repeated failures.

RunPod's HTTPS proxy makes this service reachable by anyone who learns the URL, so the key is
the protection (D-058): 32+ random characters, compared in constant time, never logged. A
client that fails `limit` times within a minute is refused (429) for `lockout_s`.
"""

from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque


class KeyGuard:
    def __init__(self, key: str, limit: int = 10, lockout_s: int = 300) -> None:
        self._key = key.encode()
        self._limit = limit
        self._lockout_s = lockout_s
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}

    def locked(self, client: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return self._locked_until.get(client, 0.0) > now

    def check(self, client: str, header: str | None, now: float | None = None) -> bool:
        """True if `header` ("Bearer <key>") carries the key. Failures count toward a lockout."""
        now = time.monotonic() if now is None else now
        scheme, _, token = (header or "").partition(" ")
        if scheme.lower() == "bearer" and hmac.compare_digest(token.strip().encode(), self._key):
            return True
        recent = self._failures[client]
        recent.append(now)
        while recent and recent[0] < now - 60:
            recent.popleft()
        if len(recent) >= self._limit:
            self._locked_until[client] = now + self._lockout_s
            recent.clear()
        return False
