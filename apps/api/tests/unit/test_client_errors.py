"""The web app's error reports reach the API log, cut short and rate-limited (D-131)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from omu.api.deps import get_principal
from omu.api.routes import client_errors


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(client_errors.router)
    who = SimpleNamespace(workspace_id=uuid.uuid4())
    app.dependency_overrides[get_principal] = lambda: who
    return TestClient(app)


def test_a_report_is_logged_and_answered_with_no_content(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    seen: list[dict[str, object]] = []
    monkeypatch.setattr(
        client_errors.log, "warning", lambda event, **kw: seen.append({"event": event, **kw})
    )
    c = _client()
    r = c.post(
        "/v1/client-errors",
        json={"message": "x" * 900, "where": "/songs/1/studio", "kind": "render"},
    )
    assert r.status_code == 204
    assert seen[0]["event"] == "client_error" and len(str(seen[0]["message"])) == 500


def test_oversized_fields_are_refused() -> None:
    assert _client().post("/v1/client-errors", json={"message": "x" * 2001}).status_code == 422


def test_reports_are_rate_limited(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    seen: list[object] = []
    monkeypatch.setattr(client_errors.log, "warning", lambda *a, **kw: seen.append(a))
    c = _client()
    for _ in range(client_errors.PER_MINUTE + 10):
        assert c.post("/v1/client-errors", json={"message": "boom"}).status_code == 204
    assert len(seen) == client_errors.PER_MINUTE
