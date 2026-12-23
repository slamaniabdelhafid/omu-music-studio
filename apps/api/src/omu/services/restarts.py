"""Restarting OMU's services from a GPU session (D-116): the worker (so the guard reads the new
pod lines) and the API (so the app's badge does). They are the omu user's systemd units, so this
works from `sudo -iu omu` without sudo; systemctl --user needs XDG_RUNTIME_DIR, set here."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable

Restarter = Callable[[str], tuple[bool, str]]
SYSTEMCTL = "/usr/bin/systemctl"  # Ubuntu 24.04


def restart(unit: str) -> tuple[bool, str]:
    """Restart omu-<unit>.service; (it is active, a short message)."""
    if unit not in ("api", "worker", "web"):
        raise ValueError(f"unknown unit: {unit}")
    env = os.environ | {
        "XDG_RUNTIME_DIR": os.environ.get(
            "XDG_RUNTIME_DIR", f"/run/user/{getattr(os, 'getuid', lambda: 0)()}"
        )
    }
    name = f"omu-{unit}.service"
    try:
        subprocess.run(  # noqa: S603 (a fixed command)
            [SYSTEMCTL, "--user", "restart", name],
            env=env,
            check=True,
            timeout=60,
            capture_output=True,
            text=True,
        )
        state = subprocess.run(  # noqa: S603
            [SYSTEMCTL, "--user", "is-active", name],
            env=env,
            check=False,
            timeout=30,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{name}: could not restart ({type(exc).__name__})"
    return state == "active", f"{name}: {state or 'unknown'}"
