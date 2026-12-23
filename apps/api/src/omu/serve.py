"""Run the API: `python -m omu.serve` (the server's systemd unit, D-068).

Binds to API_HOST:API_PORT (127.0.0.1:8000 by default) and refuses, before opening any socket,
to serve AUTH_MODE=local on an address other machines can reach.
"""

from __future__ import annotations

import sys

import uvicorn

from omu.config import ConfigError, get_settings


def main() -> int:
    settings = get_settings()
    try:
        settings.validate_for_environment()
        settings.check_bind_host(settings.api_host)
    except ConfigError as exc:
        print(f"omu.serve: refusing to start: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(
        "omu.main:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        proxy_headers=False,  # nothing sits in front of it; the client address must be real
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
