from fastapi.testclient import TestClient

from omu.config import Settings
from omu.main import create_app


def test_healthz() -> None:
    class NoQueue:
        async def enqueue_generation(self, generation_id: object) -> str:
            raise AssertionError("not used")

    settings = Settings(_env_file=None, app_secret_key="x" * 40)  # type: ignore[call-arg]
    app = create_app(settings, job_queue=NoQueue())  # type: ignore[arg-type]
    # A loopback client: the default settings are local auth, which serves only this machine.
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
