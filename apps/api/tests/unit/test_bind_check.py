# ruff: noqa: S104  (these tests feed 0.0.0.0 to the check on purpose)
"""D-068: with AUTH_MODE=local (no login) the API refuses to bind to a non-loopback address."""

from __future__ import annotations

from typing import Any

import pytest

from omu import serve
from omu.config import ConfigError, Settings, is_loopback_host
from omu.main import cli_bind_host, create_app


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_secret_key": "x" * 40,
        "personal_mode": True,
        "auth_mode_setting": "local",
    }
    return Settings(_env_file=None, **(base | kw))  # type: ignore[call-arg]


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.53", "::1", "[::1]", "localhost"])
def test_loopback_hosts(host: str) -> None:
    assert is_loopback_host(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "10.0.0.5", "omu.example"])
def test_reachable_hosts(host: str) -> None:
    assert not is_loopback_host(host)


def test_local_auth_on_a_public_address_is_refused_with_a_clear_error() -> None:
    with pytest.raises(ConfigError) as err:
        settings().check_bind_host("0.0.0.0")
    assert "AUTH_MODE=local has no login" in str(err.value)
    assert "'0.0.0.0'" in str(err.value) and "SSH tunnel" in str(err.value)
    settings().check_bind_host("127.0.0.1")  # fine


def test_clerk_mode_may_bind_anywhere() -> None:
    settings(personal_mode=False, auth_mode_setting="clerk").check_bind_host("0.0.0.0")


@pytest.mark.parametrize(
    ("argv", "env", "host"),
    [
        (["/srv/omu/.venv/bin/uvicorn", "omu.main:create_app", "--factory"], {}, None),
        (["uvicorn", "omu.main:create_app", "--host", "0.0.0.0"], {}, "0.0.0.0"),
        (["C:/x/uvicorn.exe", "app", "--host=::", "--port", "8000"], {}, "::"),
        (["uvicorn", "app"], {"UVICORN_HOST": "0.0.0.0"}, "0.0.0.0"),
        (["uvicorn", "app", "--host", "127.0.0.1"], {"UVICORN_HOST": "0.0.0.0"}, "127.0.0.1"),
        (["pytest", "-q", "--host", "0.0.0.0"], {}, None),  # not uvicorn: not our argv
    ],
)
def test_the_uvicorn_command_line_is_read(
    argv: list[str], env: dict[str, str], host: str | None
) -> None:
    assert cli_bind_host(argv, env) == host


def test_create_app_refuses_under_uvicorn_host_0000(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["uvicorn", "omu.main:create_app", "--host", "0.0.0.0"])
    monkeypatch.delenv("UVICORN_HOST", raising=False)
    with pytest.raises(ConfigError, match="must bind to a loopback address"):
        create_app(settings())


def test_create_app_starts_on_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["uvicorn", "omu.main:create_app", "--host", "127.0.0.1"])
    monkeypatch.delenv("UVICORN_HOST", raising=False)
    assert create_app(settings()).title == "OMU API"


def test_omu_serve_refuses_before_binding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(serve.uvicorn, "run", lambda *a, **k: calls.append(k))
    monkeypatch.setattr(serve, "get_settings", lambda: settings(api_host="0.0.0.0"))
    assert serve.main() == 2
    assert calls == [] and "refusing to start" in capsys.readouterr().err
    monkeypatch.setattr(serve, "get_settings", lambda: settings())
    assert serve.main() == 0
    assert calls[0]["host"] == "127.0.0.1" and calls[0]["port"] == 8000
