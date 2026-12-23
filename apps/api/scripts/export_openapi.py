"""Write the API's OpenAPI schema to a file (no server needed).

Used by the web app's `npm run gen:api` to generate typed client bindings.
Usage: uv run python scripts/export_openapi.py <out.json>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from omu.config import Settings
from omu.main import create_app


class _NoQueue:
    async def enqueue_generation(self, generation_id: object) -> str:
        raise RuntimeError("schema export only")


def main() -> None:
    out = Path(sys.argv[1])
    # Export with billing mounted: the typed client must cover both modes, and personal mode
    # only leaves routes out (D-040).
    settings = Settings(
        _env_file=None,
        app_secret_key="x" * 40,
        personal_mode=False,
        auth_mode_setting="clerk",
    )
    app = create_app(settings, job_queue=_NoQueue())
    out.write_text(json.dumps(app.openapi(), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(app.openapi()['paths'])} paths)")


if __name__ == "__main__":
    main()
