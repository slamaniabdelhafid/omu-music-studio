"""Changing the server's .env from a GPU session (D-116) without ever showing a value.

`update` sets or removes `KEY=value` lines atomically: the new file is written next to the old one
with mode 600, flushed, then renamed over it, so a crash leaves
either the old file or the new one, never half of each. An existing line keeps its place; a new
one goes at the end; a key that appears twice ends up once. A comment after a value (`KEY=x  # why`,
as in .env.example) stays when the value changes, so a session can put the file back exactly.
Values are never logged or returned.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")
# python-dotenv's rules: an optional `export `, a quoted value, or an unquoted one where a comment
# starts at white space followed by #. These functions must read a line as the app's Settings do.
_COMMENT = re.compile(r"\s+#.*$")
_QUOTED = re.compile(r"""^\s*(["'])(.*?)\1(\s*(?:#.*)?)$""")


def _name(line: str) -> str:
    left = line.partition("=")[0].strip()
    return left[len("export ") :].strip() if left.startswith("export ") else left


def _split(value_part: str) -> tuple[str, str]:
    """(the value, the comment after it, with its leading white space)."""
    q = _QUOTED.match(value_part)
    if q:
        return q.group(2), q.group(3)
    m = _COMMENT.search(value_part)
    comment = m.group(0) if m else ""
    return value_part[: len(value_part) - len(comment)].strip(), comment


def names(path: Path) -> list[str]:
    """The keys set in the file (for checks that must not see values)."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and KEY.match(_name(line)):
            out.append(_name(line))
    return out


def has(path: Path, key: str) -> bool:
    return key in names(path)


def read(path: Path, key: str) -> str | None:
    """One value, for the code that needs it (never printed by callers)."""
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and _name(line) == key:
            return _split(line.partition("=")[2])[0]
    return None


def fingerprint(path: Path, blank: tuple[str, ...] = ()) -> tuple[int, str]:
    """(number of lines, sha256 of the text), with the values of the `blank` keys taken out, so a
    value that is meant to change doesn't count (D-117). White space at a line's end doesn't count
    either. Safe to store: no value can be read back from it, and the secrets in the file make its
    hash unguessable."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and _name(line) in blank:
            left, _, value = line.partition("=")
            line = f"{left}={_split(value)[1]}"
        out.append(line.rstrip())
    return len(out), hashlib.sha256("\n".join(out).encode()).hexdigest()


def update(path: Path, changes: dict[str, str | None]) -> None:
    """Set (a string) or remove (None) each key. Refuses a malformed key or a value with a line
    break before touching the file."""
    for key, value in changes.items():
        if not KEY.match(key):
            raise ValueError(f"not a valid .env key: {key!r}")
        if value is not None and ("\n" in value or "\r" in value):
            raise ValueError(f"the value for {key} contains a line break")
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    done: set[str] = set()
    for line in lines:
        name = _name(line) if "=" in line else None
        if name in changes:
            value = changes[name]
            if value is not None and name not in done:
                left, _, old = line.partition("=")
                out.append(f"{left}={value}{_split(old)[1]}")
            done.add(name)
            continue
        out.append(line)
    for key, value in changes.items():
        if key not in done and value is not None:
            out.append(f"{key}={value}")
    mode = 0o600  # the server's .env is the owner's secrets: always owner-only
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
