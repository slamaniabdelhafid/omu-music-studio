"""`gpu.py session` (D-116) with a fake RunPod, a fake pod (receiver and GPU service, in memory:
no server, no port, no network) and a copy of a real-shaped .env. Nothing here calls RunPod."""

from __future__ import annotations

import json
import stat
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from omu.config import Settings
from omu.providers.runpod import Offer, PodSpec, PodState, RunPodError
from omu.services import env_file, gpu_session, session_state
from omu.services.gpu_control import Outcome

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
KEY = "f" * 64  # the session's fresh GPU key
RTX = "NVIDIA GeForce RTX 4090"
L40S = "NVIDIA L40S"

# The server's .env between sessions, in shape (fake values): mock providers, no pod lines.
ENV_BETWEEN = """APP_ENV=development
PERSONAL_MODE=true
AUTH_MODE=local
LOCAL_OWNER_WORKSPACE_ID=2025dc54-0000-0000-0000-000000000000
CORS_ORIGINS=["http://localhost:3000","http://127.0.0.1:3000"]
API_PUBLIC_URL=http://localhost:8000
NEXT_PUBLIC_API_URL=http://localhost:8000
DATABASE_URL=postgresql+asyncpg://omu:omu@127.0.0.1:5433/omu
REDIS_URL=redis://127.0.0.1:6380/0
QDRANT_URL=http://127.0.0.1:6333
LLM_PROVIDER=anthropic
ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic
ANTHROPIC_API_KEY=ds-fake
LLM_MODEL=deepseek-v4-pro
STORAGE_PROVIDER=local
EMBEDDINGS_PROVIDER=local
VECTOR_PROVIDER=qdrant
AUDIO_DSP_PROVIDER=native
MUSIC_PROVIDER=mock
SEPARATION_PROVIDER=mock
STT_PROVIDER=mock
GPU_GUARD_ENABLED=true
RUNPOD_POD_ID=
ACE_STEP_BASE_URL=
ACE_STEP_API_KEY=
SPEND_EXTRA_USD=0.13
APP_SECRET_KEY=app-fake
RUNPOD_API_KEY=rp-fake
STOPPED_POD_USD_PER_HOUR=0
"""


class FakeRunPod:
    def __init__(self) -> None:
        self.stock: dict[str, tuple[str, float | None]] = {
            RTX: ("Medium", 0.89),
            L40S: ("High", 0.86),
        }
        self.calls: list[str] = []
        self.created: list[PodSpec] = []
        self.listed: list[PodState] = []
        self.create_error: RunPodError | None = None
        self.create_happens_anyway = False  # RunPod made it, but its answer got lost
        self.running_after = 0  # GET polls before RUNNING; -1 = never
        self.cost = 0.89
        self.gone_after = 0  # GET polls after terminate before RunPod forgets it; -1 = never
        self.terminated: list[str] = []
        self.pods_fail = False  # RunPod's pod list doesn't answer
        self.pods_fail_after_create = False  # ...from the create call on
        self.price_missing = False  # RunPod's answers carry no cost (v2's hourly rate)
        self._polls = 0
        self._polls_after_terminate = 0

    async def offer(self, gpu_type_id: str, **kw: Any) -> Offer:
        self.calls.append(f"offer {gpu_type_id}")
        self.offer_kw = kw
        stock, price = self.stock.get(gpu_type_id, ("None", None))
        name = {RTX: "RTX 4090", L40S: "L40S"}.get(gpu_type_id, gpu_type_id)
        return Offer(gpu_type_id, name, 24, stock, price)

    async def create(self, spec: PodSpec) -> PodState:
        self.calls.append("create")
        self.created.append(spec)
        if self.pods_fail_after_create:
            self.pods_fail = True
        if self.create_error is not None:
            if self.create_happens_anyway:
                self.listed.append(
                    PodState("pod9abcd", "RUNNING", self.cost, None, None, name=spec.name)
                )
            raise self.create_error
        pod = PodState(
            "pod9abcd",
            "CREATED",
            None if self.price_missing else self.cost,
            None,
            None,
            name=spec.name,
            data_center="EU-RO-1",
        )
        self.listed.append(pod)
        return pod

    async def pod(self, pod_id: str) -> PodState:
        self.calls.append(f"get {pod_id}")
        if pod_id in self.terminated:
            self._polls_after_terminate += 1
            if self.gone_after >= 0 and self._polls_after_terminate > self.gone_after:
                raise RunPodError("RunPod has no such pod", "no_pod")
            return PodState(pod_id, "EXITED", self.cost, None, None)
        self._polls += 1
        running = self.running_after >= 0 and self._polls > self.running_after
        cost = None if self.price_missing else self.cost
        return PodState(pod_id, "RUNNING" if running else "CREATED", cost, None, None)

    async def pods(self) -> list[PodState]:
        if self.pods_fail:
            raise RunPodError("could not reach RunPod: ConnectTimeout", "unreachable")
        return [p for p in self.listed if p.pod_id not in self.terminated or (self.gone_after < 0)]

    async def terminate(self, pod_id: str) -> None:
        self.calls.append(f"terminate {pod_id}")
        self.terminated.append(pod_id)


@dataclass
class FakePod:
    """The pod's HTTPS address: the bootstrap receiver, then the GPU service."""

    upload_status: int = 200
    statuses: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"phase": "setup", "models_gb": 0},
            {"phase": "acestep", "models_gb": 5.0},
            {"phase": "acestep", "models_gb": 15.0},
            {"phase": "handover", "models_gb": 20.0},
        ]
    )
    uploads: list[tuple[str | None, str | None, bytes]] = field(default_factory=list)
    status_auth: list[str | None] = field(default_factory=list)
    receiver_up_after: int = 0  # PUTs that fail (proxy not ready) before the receiver answers

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "PUT" and request.url.path == "/bootstrap/code":
            if self.receiver_up_after > 0:
                self.receiver_up_after -= 1
                raise httpx.ConnectError("proxy not ready")
            self.uploads.append(
                (
                    request.headers.get("authorization"),
                    request.headers.get("x-sha256"),
                    request.content,
                )
            )
            return httpx.Response(self.upload_status, json={"detail": "ok or not"})
        if request.url.path == "/bootstrap/status":
            self.status_auth.append(request.headers.get("authorization"))
            if self.statuses:
                return httpx.Response(200, json=self.statuses.pop(0))
            return httpx.Response(404, json={"detail": "not found"})  # omu-gpu now has the port
        return httpx.Response(404)

    def client(self, url: str) -> httpx.AsyncClient:
        assert url == "https://pod9abcd-8000.proxy.runpod.net"
        return httpx.AsyncClient(base_url=url, transport=httpx.MockTransport(self.handler))


@dataclass
class FakeChecks:
    healthy: bool = True
    smoke_ok: bool = True
    transcribe_ok: bool = True
    seen_keys: list[str] = field(default_factory=list)

    async def health(self, settings: Settings) -> Outcome:
        self.seen_keys.append(settings.ace_step_api_key.get_secret_value())
        return Outcome(0 if self.healthy else 1, ["healthy" if self.healthy else "down"])

    async def smoke(self, settings: Settings) -> Outcome:
        return Outcome(0 if self.smoke_ok else 1, ["smoke"])

    async def transcribe(self, settings: Settings) -> Outcome:
        return Outcome(0 if self.transcribe_ok else 1, ["transcribe"])


@dataclass
class World:
    tmp: Path
    runpod: FakeRunPod = field(default_factory=FakeRunPod)
    pod: FakePod = field(default_factory=FakePod)
    checks: FakeChecks = field(default_factory=FakeChecks)
    answers: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    restarts: list[str] = field(default_factory=list)
    ended: list[str] = field(default_factory=list)
    recorded: list[tuple[str, datetime, float]] = field(default_factory=list)
    record_fails: bool = False
    spent: float = 2.76
    unknown: tuple[str, ...] = ()
    song: bool = False
    settings_kw: dict[str, Any] = field(default_factory=dict)

    @property
    def env(self) -> Path:
        return self.tmp / ".env"

    @property
    def state_path(self) -> Path:
        return self.tmp / "data" / "gpu-session.json"

    def cfg(self, **kw: Any) -> gpu_session.Config:
        base: dict[str, Any] = {"env_path": self.env, "state_path": self.state_path, "poll_s": 10}
        return gpu_session.Config(**(base | kw))

    def deps(self) -> gpu_session.Deps:
        settings = Settings(
            _env_file=None,
            app_secret_key="x" * 40,
            runpod_api_key=SecretStr("rp-fake"),
            gpu_guard_enabled=True,
            runpod_pod_id="",
            **self.settings_kw,
        )

        def ask(prompt: str) -> str:
            self.asked.append(prompt)
            if not self.answers:
                raise AssertionError(f"unexpected question: {prompt}")
            return self.answers.pop(0)

        async def spend() -> tuple[float, tuple[str, ...]]:
            return self.spent, self.unknown

        async def song_active() -> bool:
            return self.song

        async def record_end(pod_id: str, now: datetime) -> None:
            self.ended.append(pod_id)

        async def record_created(pod_id: str, created: datetime, rate: float) -> None:
            if self.record_fails:
                raise OSError("database unreachable")
            self.recorded.append((pod_id, created, rate))

        async def no_sleep(_: float) -> None:
            return None

        def restart(unit: str) -> tuple[bool, str]:
            self.restarts.append(unit)
            return True, f"omu-{unit}.service: active"

        return gpu_session.Deps(
            settings=settings,
            runpod=self.runpod,
            checks=self.checks,
            restart=restart,
            pod_http=self.pod.client,
            code=lambda: b"PK fake zip",
            bootstrap=lambda: b"print('bootstrap')",
            spend=spend,
            song_active=song_active,
            record_end=record_end,
            record_created=record_created,
            ask=ask,
            say=self.said.append,
            sleep=no_sleep,
            now=lambda: NOW,
            new_key=lambda: KEY,
        )

    def text(self) -> str:
        return "\n".join(self.said + self.asked)


@pytest.fixture
def w(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.env.write_text(ENV_BETWEEN)
    world.env.chmod(0o600)
    return world


def env_lines(w: World) -> dict[str, str]:
    return dict(line.split("=", 1) for line in w.env.read_text().splitlines() if "=" in line)


GO = ["2.00", "start"]  # the limit, then the confirmation


# --- the read-only check ---------------------------------------------------------------------


async def test_check_lists_each_gpu_and_creates_nothing(w: World) -> None:
    w.runpod.stock = {RTX: ("None", None), L40S: ("High", 0.99)}
    assert await gpu_session.check(w.cfg(), w.deps()) == 0
    text = w.text()
    assert "1. RTX 4090: none in stock, price unknown, tested with OMU" in text
    # 0.99 + 90 GB disk (0.0123/h) = 1.002: over the $1.00 maximum
    assert "2. L40S: High, $1.002/h, over your maximum, NOT TESTED WITH OMU" in text
    assert "No tested GPU is available right now" in text
    assert "create" not in w.runpod.calls and w.asked == []
    assert w.env.read_text() == ENV_BETWEEN


async def test_check_says_when_the_4090_is_available(w: World) -> None:
    await gpu_session.check(w.cfg(), w.deps())
    assert "1. RTX 4090: Medium, $0.902/h, tested with OMU" in w.text()
    assert "The RTX 4090 is available now. To start:" in w.text()


# --- nothing is created before the owner confirms ---------------------------------------------


@pytest.mark.parametrize(
    ("answers", "words"),
    [
        (["2.00", "no"], "Nothing was created"),
        (["2.00", ""], "Nothing was created"),
        (["lots"], "not an amount"),
        (["0"], "more than $0"),
        (["50"], "at most $17.24"),  # 20 - 2.76 left under the cap
        (["0.20"], "less than 30 minutes"),
    ],
)
async def test_nothing_is_created_until_gpu_price_and_limit_are_confirmed(
    w: World, answers: list[str], words: str
) -> None:
    w.answers = answers
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert words in w.text()
    assert "create" not in w.runpod.calls
    assert w.env.read_text() == ENV_BETWEEN
    assert session_state.load(w.state_path) is None


async def test_the_price_and_the_limit_are_shown_before_the_question(w: World) -> None:
    w.answers = ["2.00", "no"]
    await gpu_session.start(w.cfg(), w.deps())
    assert "RTX 4090: Medium, $0.902/h, tested with OMU" in w.said[1]
    assert "1 hour is about $0.90" in w.asked[0]
    assert "RTX 4090 at $0.902/h. Your limit: $2.00" in w.text()
    assert w.asked[1].startswith("Type 'start' to create the pod and start paying")


async def test_an_untested_gpu_is_never_chosen_automatically(w: World) -> None:
    w.runpod.stock = {RTX: ("None", None), L40S: ("High", 0.86)}
    w.answers = [""]  # Enter: stop
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "NOT TESTED WITH OMU" in w.text() and "Stopped. Nothing was created." in w.text()
    assert "create" not in w.runpod.calls


async def test_an_untested_gpu_can_be_picked_by_number_with_a_warning(w: World) -> None:
    w.runpod.stock = {RTX: ("None", None), L40S: ("High", 0.86)}
    w.answers = ["2", "2.00", "start"]
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "which OMU has never run on" in w.text()
    assert w.runpod.created[0].gpu_type_id == L40S


async def test_a_4090_over_the_maximum_price_is_refused_with_the_reason(w: World) -> None:
    w.runpod.stock = {RTX: ("High", 1.20)}
    assert await gpu_session.start(w.cfg(gpus=(RTX,)), w.deps()) == 1
    assert "costs $1.212/h, over your maximum of $1.000/h" in w.text()
    assert "create" not in w.runpod.calls


@pytest.mark.parametrize(
    ("setup", "words"),
    [
        ({"unknown": ("pod x: 0.3 h stopped, rate unknown",)}, "Unknown charge"),
        ({"spent": 15.0}, "reached your ask point"),
    ],
)
async def test_unknown_charges_and_the_ask_point_stop_before_any_question(
    w: World, setup: dict[str, Any], words: str
) -> None:
    for k, v in setup.items():
        setattr(w, k, v)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert words in w.text() and w.asked == [] and "create" not in w.runpod.calls


# --- the whole way to Ready ------------------------------------------------------------------


async def test_start_reaches_ready_and_the_key_is_never_shown(w: World) -> None:
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(idle_minutes=40), w.deps()) == 0
    spec = w.runpod.created[0]
    assert spec.gpu_type_id == RTX and spec.cloud_type == "SECURE"
    # "CUDA 13.0 or newer" (D-116): a floor, not RunPod's exact match. The 2026-10-31 host had 13.2,
    # and an exact "13.0" found no stock at all on 2026-12-12 (owner's S1 report).
    assert spec.cuda_versions == () and spec.min_cuda_version == "13.0"
    assert w.runpod.offer_kw["cuda_versions"] == ()
    assert w.runpod.offer_kw["min_cuda_version"] == "13.0"
    assert spec.container_disk_gb == 90
    assert spec.env["OMU_GPU_API_KEY"] == KEY and spec.env["OMU_BOOTSTRAP"]
    env = env_lines(w)
    assert env["RUNPOD_POD_ID"] == "pod9abcd"
    assert env["ACE_STEP_BASE_URL"] == "https://pod9abcd-8000.proxy.runpod.net"
    # The guard counts the GPU rate without the disk: its limit is the owner's $2.00 minus the
    # disk's cost over the longest session (3 h 15 min x $0.0123/h = $0.04).
    assert env["GPU_GUARD_TERMINATE"] == "true" and env["GPU_SESSION_LIMIT_USD"] == "1.96"
    assert env["GPU_IDLE_STOP_MINUTES"] == "40" and env["ACE_STEP_API_KEY"] == KEY
    assert env["MUSIC_PROVIDER"] == "ace_step" and env["STT_PROVIDER"] == "faster_whisper"
    # The guard watches from creation; the switch restarts the worker and the API.
    assert w.restarts == ["worker", "worker", "api"]
    auth, sha, body = w.pod.uploads[0]
    assert auth == f"Bearer {KEY}" and body == b"PK fake zip" and sha
    assert session_state.load(w.state_path).step == "ready"  # type: ignore[union-attr]
    assert "Ready: RTX 4090" in w.text() and "session end" in w.said[-1]
    assert KEY not in w.text()
    assert KEY not in w.state_path.read_text()
    if sys.platform != "win32":
        assert stat.S_IMODE(w.env.stat().st_mode) == 0o600


def dl(gb: float, log: int = 0, **kw: Any) -> dict[str, Any]:
    """A receiver status while ACE-Step's models download (D-166)."""
    return {"phase": "acestep", "models_gb": 3.4, "acestep_gb": gb, "acestep_log_bytes": log} | kw


async def test_progress_is_shown_with_an_estimate_and_the_file_being_fetched(w: World) -> None:
    # 1 GB per 10-second poll: the estimate starts after 60 s; at 8 GB after 70 s, 2.1 GB are left.
    newest = {"name": "acestep-5Hz-lm-1.7B/model.safetensors", "gb": 1.2, "partial": True}
    w.pod.statuses = (
        [{"phase": "setup", "models_gb": 0}]
        + [dl(1.0 * i, newest=newest) for i in range(1, 9)]
        + [{"phase": "handover", "models_gb": 3.4, "acestep_gb": 10.1}]
    )
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    assert any(
        "ACE-Step models: 8.0 of 10.1 GB, about 1 min left;"
        " now acestep-5Hz-lm-1.7B/model.safetensors (1.20 GB so far)" in s
        for s in w.said
    ), w.said


async def test_the_code_waits_for_the_receiver_to_come_up(w: World) -> None:
    w.pod.receiver_up_after = 3
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert len(w.pod.uploads) == 1


# --- failure paths: each one ends the session and leaves .env as it was ---------------------


def assert_cleaned_up(w: World) -> None:
    assert "terminate pod9abcd" in w.runpod.calls
    assert w.env.read_text() == ENV_BETWEEN  # mock providers, no pod lines, no GPU key
    assert session_state.load(w.state_path) is None
    assert "Session ended" in w.text()


async def test_create_rejected_creates_nothing_and_leaves_env_as_it_was(w: World) -> None:
    w.runpod.create_error = RunPodError(
        "RunPod request failed (400): There are no longer any instances available", "rejected"
    )
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "did not create the pod: RunPod request failed (400): There are no longer" in w.text()
    assert "Nothing was created" in w.text()
    assert w.env.read_text() == ENV_BETWEEN and session_state.load(w.state_path) is None
    assert not any(c.startswith("terminate") for c in w.runpod.calls)


async def test_a_create_that_errored_but_happened_is_found_by_name(w: World) -> None:
    w.runpod.create_error = RunPodError("RunPod request failed (502)", "failed")
    w.runpod.create_happens_anyway = True
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert env_lines(w)["RUNPOD_POD_ID"] == "pod9abcd"


async def test_a_pod_that_never_runs_is_terminated_after_10_minutes(w: World) -> None:
    w.runpod.running_after = -1
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "not running after 10 minutes" in w.text()
    assert_cleaned_up(w)
    assert w.ended == ["pod9abcd"]


@pytest.mark.parametrize("status", [400, 401, 410])
async def test_a_refused_upload_ends_the_session(w: World, status: int) -> None:
    w.pod.upload_status = status
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert f"the pod refused the code ({status})" in w.text()
    assert_cleaned_up(w)


async def test_a_receiver_that_never_answers_ends_the_session(w: World) -> None:
    w.pod.receiver_up_after = 10_000
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "did not take the code within 20 minutes" in w.text()
    assert_cleaned_up(w)


async def test_a_failed_setup_ends_the_session_with_its_last_lines(w: World) -> None:
    w.pod.statuses = [
        {"phase": "setup", "models_gb": 0},
        {"phase": "failed", "detail": "setup failed", "log_tail": ["CudaCheck(ok=False ...)"]},
    ]
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "setup failed. The pod's last 1 log line:\n    CudaCheck(ok=False ...)" in w.text()
    assert_cleaned_up(w)


async def test_a_stalled_model_download_ends_the_session_after_3_minutes_with_its_log(
    w: World,
) -> None:
    """S1, 2026-12-12: 10 minutes of a stuck number cost money and told nothing. Now 3 minutes
    with neither more bytes nor more log, and ACE-Step's last log lines are in the reason."""
    tail = ["model.safetensors:  62%|######2   | 2.30G/3.71G [01:10<00:40, 33MB/s]"]
    w.pod.statuses = [{"phase": "setup", "models_gb": 0}] + [
        dl(6.0, log=5000, acestep_tail=tail) for _ in range(200)
    ]
    w.checks.healthy = False
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "the model download stopped at 6.0 of 10.1 GB (no progress for 3 min)" in w.text()
    assert "2.30G/3.71G" in w.text()
    assert len(w.pod.status_auth) <= 1 + 18 + 2  # setup, 3 minutes of 10-second polls, margin
    assert_cleaned_up(w)


async def test_a_growing_download_log_is_progress_too(w: World) -> None:
    """The bytes may land where the counter can't see them (a cache): the log still moves."""
    w.pod.statuses = (
        [{"phase": "setup", "models_gb": 0}]
        + [dl(6.0, log=1000 * i) for i in range(1, 31)]  # 5 minutes, the log growing
        + [{"phase": "handover", "models_gb": 3.4, "acestep_gb": 10.1}]
    )
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0, w.text()


async def test_loading_after_the_download_is_not_a_stall(w: World) -> None:
    """All 10.1 GB are there and ACE-Step loads them quietly: only the time limit applies."""
    w.pod.statuses = (
        [{"phase": "setup", "models_gb": 0}]
        + [dl(10.1, log=7000) for _ in range(60)]  # 10 minutes with no change
        + [{"phase": "handover", "models_gb": 3.4, "acestep_gb": 10.1}]
    )
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0, w.text()
    assert any("ACE-Step models downloaded (10.1 GB); loading them" in s for s in w.said)


async def test_a_crawling_setup_ends_the_session(w: World) -> None:
    w.pod.statuses = [{"phase": "setup", "models_gb": 0} for _ in range(500)]
    w.checks.healthy = False
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "setup took too long" in w.text()
    assert_cleaned_up(w)


@pytest.mark.parametrize("which", ["smoke_ok", "transcribe_ok"])
async def test_a_failed_smoke_or_transcription_ends_the_session(w: World, which: str) -> None:
    setattr(w.checks, which, False)
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "failed" in w.text()
    assert_cleaned_up(w)


async def test_a_price_above_the_maximum_after_creation_ends_it_at_once(w: World) -> None:
    w.runpod.cost = 1.40  # RunPod charged more than its list said
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "over your maximum" in w.text()
    assert_cleaned_up(w)


# --- a closed terminal: run it again ----------------------------------------------------------


async def stop_after(w: World, step: str) -> None:
    """Run start, then rewind the progress file to `step`: as if the terminal closed there."""
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    st = session_state.load(w.state_path)
    assert st is not None
    st.step = step
    session_state.save(w.state_path, st)
    w.said.clear()


async def test_start_again_after_a_closed_terminal_continues_where_it_was(w: World) -> None:
    await stop_after(w, "code_sent")
    w.pod.statuses = [{"phase": "handover", "models_gb": 20.0}]
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "A session is in progress: RTX 4090, step 'code_sent'" in w.text()
    assert "Ready: RTX 4090" in w.text()
    assert w.runpod.calls.count("create") == 1  # never a second pod
    assert w.asked[-1].startswith("Type 'start'")  # no new questions on resume


async def test_start_again_when_the_hand_over_happened_meanwhile(w: World) -> None:
    await stop_after(w, "setup")
    w.pod.statuses = []  # the receiver is gone; the GPU service answers health
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "Ready: RTX 4090" in w.text()


async def test_closed_while_creating_finds_the_pod_by_name(w: World) -> None:
    w.answers = ["2.00", "start"]
    st = session_state.SessionState(
        session_id="s",
        step="creating",
        pod_name="omu-session-x",
        gpu_type_id=RTX,
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.902,
        limit_usd=2.0,
        created_at=NOW.isoformat(),
    )
    session_state.save(w.state_path, st)
    w.runpod.listed.append(PodState("pod9abcd", "RUNNING", 0.89, None, None, name="omu-session-x"))
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "Found the pod by its name: pod9abcd" in w.text() and "create" not in w.runpod.calls


async def test_closed_while_creating_with_no_pod_starts_clean(w: World) -> None:
    st = session_state.SessionState(
        session_id="s",
        step="creating",
        pod_name="omu-session-x",
        gpu_type_id=RTX,
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.902,
        limit_usd=2.0,
        created_at=NOW.isoformat(),
    )
    session_state.save(w.state_path, st)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "No pod was created" in w.text()
    assert session_state.load(w.state_path) is None


async def test_status_says_where_it_stands_and_what_to_do(w: World) -> None:
    await stop_after(w, "setup")
    await gpu_session.status(w.cfg(), w.deps())
    text = w.text()
    assert "RTX 4090 at $0.902/h, limit $2.00, step 'setup'" in text
    assert "Pod pod9abcd:" in text and "Next: Continue:" in text and "session end" in text


async def _ready_then_the_guard_terminates(w: World) -> None:
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    w.runpod.terminated.append("pod9abcd")  # the guard did it: session end hasn't run
    w.said.clear()


async def test_status_after_the_guard_terminated_says_gone_not_make_songs(w: World) -> None:
    await _ready_then_the_guard_terminates(w)
    assert await gpu_session.status(w.cfg(), w.deps()) == 0
    text = w.text()
    assert "Pod pod9abcd: gone" in text and "the guard terminated it" in text
    assert "Make songs" not in text and "Next: Put .env back:" in text and "session end" in text


async def test_start_after_the_guard_terminated_says_gone_not_ready(w: World) -> None:
    await _ready_then_the_guard_terminates(w)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    text = w.text()
    assert "The pod is gone" in text and "It is ready" not in text and "session end" in text
    assert w.runpod.calls.count("create") == 1  # no second pod


async def test_end_after_the_guard_terminated_puts_env_back(w: World) -> None:
    await _ready_then_the_guard_terminates(w)
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert w.env.read_text() == ENV_BETWEEN and session_state.load(w.state_path) is None
    assert "the same as before the session" in w.text() and w.ended == ["pod9abcd"]


async def test_a_stopped_pod_is_not_called_ready(w: World) -> None:
    await _ready_then_the_guard_terminates(w)
    w.runpod.gone_after = -1  # RunPod still lists it, as EXITED
    await gpu_session.status(w.cfg(), w.deps())
    assert "Pod pod9abcd: EXITED" in w.text() and "isn't running" in w.text()
    assert "Make songs" not in w.text()
    w.said.clear()
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "It is ready" not in w.text() and "isn't running" in w.text()


async def test_a_running_pod_is_still_ready(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.said.clear()
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "It is ready" in w.text()
    w.said.clear()
    await gpu_session.status(w.cfg(), w.deps())
    assert "Next: Make songs" in w.text() and "gone" not in w.text()


async def test_runpod_not_answering_is_never_called_gone(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.said.clear()

    async def down(pod_id: str) -> PodState:
        raise RunPodError("could not reach RunPod: ConnectTimeout", "unreachable")

    w.runpod.pod = down  # type: ignore[method-assign]
    await gpu_session.status(w.cfg(), w.deps())
    assert "could not reach RunPod" in w.text() and "gone" not in w.text()
    w.said.clear()
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "can't be asked" in w.text() and "It is ready" not in w.text()


async def test_status_without_a_session(w: World) -> None:
    await gpu_session.status(w.cfg(), w.deps())
    assert "No GPU session." in w.text() and "session start --check" in w.text()


# --- orphans ----------------------------------------------------------------------------------


async def test_an_orphan_pod_blocks_a_new_start_and_session_end_removes_it(w: World) -> None:
    w.runpod.listed.append(PodState("old1", "RUNNING", 0.89, None, None, name="omu-session-old"))
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "A pod from an earlier session still exists: old1" in w.text()
    assert "create" not in w.runpod.calls
    w.said.clear()
    await gpu_session.status(w.cfg(), w.deps())
    assert "a session pod still exists: old1" in w.text()
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "terminate old1" in w.runpod.calls and w.ended == ["old1"]


# --- end ----------------------------------------------------------------------------------------


async def test_end_puts_env_back_exactly_as_between_sessions(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(idle_minutes=40), w.deps())
    assert w.env.read_text() != ENV_BETWEEN
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert w.env.read_text() == ENV_BETWEEN
    if sys.platform != "win32":
        assert stat.S_IMODE(w.env.stat().st_mode) == 0o600
    assert w.restarts[-2:] == ["worker", "api"]
    assert "Session ended" in w.text() and "reconcile" in w.said[-1]


async def test_end_empties_an_old_gpu_key_too(w: World) -> None:
    """The key left by a manual session: the line stays, empty, and counts as the same .env."""
    w.env.write_text(ENV_BETWEEN.replace("ACE_STEP_API_KEY=", "ACE_STEP_API_KEY=" + "o" * 64))
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    await gpu_session.end(w.cfg(), w.deps())
    assert w.env.read_text() == ENV_BETWEEN
    assert "the same as before the session" in w.text() and "WARNING" not in w.text()


def test_the_between_file_has_the_lines_the_owner_expects() -> None:
    lines = dict(x.split("=", 1) for x in ENV_BETWEEN.splitlines())
    assert lines["RUNPOD_POD_ID"] == lines["ACE_STEP_BASE_URL"] == lines["ACE_STEP_API_KEY"] == ""
    assert "GPU_GUARD_TERMINATE" not in lines


async def test_end_of_a_session_says_the_line_count_and_shows_no_value(w: World) -> None:
    n = len(ENV_BETWEEN.splitlines())
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    await gpu_session.end(w.cfg(), w.deps())
    assert f".env check: {n} lines, the same as before the session" in w.text()
    assert KEY not in w.text() and "ds-fake" not in w.text()


async def test_end_keeps_inline_comments_and_the_owners_idle_minutes(w: World) -> None:
    """A .env made from .env.example has comments after values: back byte for byte."""
    text = (
        ENV_BETWEEN.replace("ACE_STEP_BASE_URL=", "ACE_STEP_BASE_URL=     # the pod's address")
        .replace("MUSIC_PROVIDER=mock", "MUSIC_PROVIDER=mock  # mock or ace_step")
        .replace("GPU_GUARD_ENABLED=true", "GPU_GUARD_ENABLED=true\nGPU_IDLE_STOP_MINUTES=20")
    )
    w.env.write_text(text)
    w.answers = list(GO)
    await gpu_session.start(w.cfg(idle_minutes=5), w.deps())
    assert env_lines(w)["GPU_IDLE_STOP_MINUTES"].startswith("5")
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert w.env.read_text() == text
    assert "the same as before the session" in w.text()


async def test_a_comment_on_an_empty_pod_line_is_not_a_pod(w: World) -> None:
    text = ENV_BETWEEN.replace("RUNPOD_POD_ID=", "RUNPOD_POD_ID=   # filled in by a session")
    w.env.write_text(text)
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "No GPU session to end" in w.text() and w.runpod.calls.count("terminate") == 0
    assert w.env.read_text() == text


async def test_a_line_the_file_never_had_is_not_left_behind(w: World) -> None:
    text = "".join(
        f"{x}\n"
        for x in ENV_BETWEEN.splitlines()
        if not x.startswith(("RUNPOD_POD_ID", "ACE_STEP_BASE_URL", "ACE_STEP_API_KEY"))
    )
    w.env.write_text(text)
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    await gpu_session.end(w.cfg(), w.deps())
    assert w.env.read_text() == text


async def test_a_changed_env_is_reported_by_name_without_values(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.env.write_text(w.env.read_text().replace("SPEND_EXTRA_USD=0.13\n", "NEW_THING=secret9\n"))
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    said = w.text()
    assert "WARNING: .env is NOT the same" in said
    assert "lines lost: SPEND_EXTRA_USD" in said and "lines added: NEW_THING" in said
    assert "secret9" not in said


async def test_a_changed_value_is_reported_without_showing_it(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.env.write_text(w.env.read_text().replace("SPEND_EXTRA_USD=0.13", "SPEND_EXTRA_USD=9.99"))
    await gpu_session.end(w.cfg(), w.deps())
    assert "a value or the order differs" in w.text() and "9.99" not in w.text()


async def test_end_of_a_manual_session_never_touches_its_key(w: World) -> None:
    """No progress file means no one-click session: the owner's key stays (D-117)."""
    key = "m" * 64
    w.env.write_text(
        ENV_BETWEEN.replace("ACE_STEP_API_KEY=", f"ACE_STEP_API_KEY={key}").replace(
            "RUNPOD_POD_ID=", "RUNPOD_POD_ID=manual123"
        )
    )
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "terminate manual123" in w.runpod.calls
    env = env_lines(w)
    assert env["ACE_STEP_API_KEY"] == key and env["RUNPOD_POD_ID"] == ""


async def test_an_empty_pod_line_is_not_a_session(w: World) -> None:
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "No GPU session to end" in w.text() and w.restarts == []


async def test_end_refuses_while_a_song_is_running_unless_forced(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.song = True
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert "A song is in the studio" in w.text() and "session end --force" in w.text()
    assert not any(c.startswith("terminate") for c in w.runpod.calls)
    assert await gpu_session.end(w.cfg(), w.deps(), force=True) == 0
    assert "terminate pod9abcd" in w.runpod.calls


async def test_end_keeps_the_guard_on_a_pod_runpod_still_lists(w: World) -> None:
    """Review of D-116 (B2): a pod not confirmed gone stays watched; only the providers go back."""
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.runpod.gone_after = -1
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert "is still listed by RunPod. The guard keeps watching it." in w.text()
    assert "Terminate it in the RunPod console" in w.text()
    env = env_lines(w)
    assert env["MUSIC_PROVIDER"] == "mock" and env["STT_PROVIDER"] == "mock"
    assert env["RUNPOD_POD_ID"] == "pod9abcd" and env["GPU_GUARD_TERMINATE"] == "true"
    assert "GPU_SESSION_LIMIT_USD" in env and "ACE_STEP_API_KEY" in env
    # Once RunPod lets go of it, running end again puts .env back fully.
    w.runpod.gone_after = 0
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert w.env.read_text() == ENV_BETWEEN


async def test_end_with_nothing_running(w: World) -> None:
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "No GPU session to end" in w.text()
    assert w.env.read_text() == ENV_BETWEEN


async def test_no_message_is_long_and_each_failure_names_the_next_command(w: World) -> None:
    w.runpod.running_after = -1
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    assert all(len(line) <= 300 for line in w.said)
    assert any("gpu.py" in line for line in w.said[-3:])


def test_the_progress_file_never_holds_the_key(w: World) -> None:
    st = session_state.SessionState(
        session_id="s",
        step="ready",
        pod_name="omu-session-x",
        gpu_type_id=RTX,
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.9,
        limit_usd=2.0,
        created_at=NOW.isoformat(),
    )
    session_state.save(w.state_path, st)
    assert "KEY" not in json.dumps(json.loads(w.state_path.read_text())).upper().replace(
        "GPU_TYPE_ID", ""
    )


# --- review of D-116: no path may leave a pod running unwatched -------------------------------


async def test_an_unclear_create_is_never_called_nothing(w: World) -> None:
    """B1: the create times out and RunPod's pod list doesn't answer either: a pod may exist."""
    w.runpod.create_error = RunPodError("could not reach RunPod: ReadTimeout", "unreachable")
    w.runpod.pods_fail_after_create = True
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "a pod may exist and cost money" in w.text() and "session status" in w.text()
    assert "Nothing was created" not in w.text()
    st = session_state.load(w.state_path)
    assert st is not None and st.step == "creating"  # kept, to look again
    assert env_lines(w).get("ACE_STEP_API_KEY") == KEY  # kept: the pod may hold it


async def test_after_an_unclear_create_start_again_finds_and_guards_the_pod(w: World) -> None:
    w.runpod.create_error = RunPodError("could not reach RunPod: ReadTimeout", "unreachable")
    w.runpod.create_happens_anyway = True
    w.runpod.pods_fail_after_create = True
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.runpod.pods_fail = False  # a minute later RunPod answers again
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "Found the pod by its name: pod9abcd" in w.text()
    assert env_lines(w)["RUNPOD_POD_ID"] == "pod9abcd"
    assert w.runpod.calls.count("create") == 1


async def test_a_new_pod_slow_to_be_listed_is_still_found(w: World) -> None:
    """B1: three clean listings are needed before "nothing exists"; a pod showing up on the
    second listing is found."""
    w.runpod.create_error = RunPodError("RunPod request failed (502)", "failed")
    calls = {"n": 0}
    real = w.runpod.pods

    async def slow() -> list[PodState]:
        if w.runpod.created:  # count the listings after the create (D-141 adds one before it)
            calls["n"] += 1
        if calls["n"] == 2:
            w.runpod.listed.append(
                PodState("pod9abcd", "RUNNING", 0.89, None, None, name=w.runpod.created[0].name)
            )
        return await real()

    w.runpod.pods = slow  # type: ignore[method-assign]
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert env_lines(w)["RUNPOD_POD_ID"] == "pod9abcd"


async def test_resume_arms_the_guard_again(w: World) -> None:
    """S1: the terminal closed after the pod id was saved but before .env and the restart."""
    await stop_after(w, "code_sent")
    from omu.services import env_file

    env_file.update(
        w.env,
        {
            k: None
            for k in (
                "RUNPOD_POD_ID",
                "ACE_STEP_BASE_URL",
                "GPU_GUARD_TERMINATE",
                "GPU_SESSION_LIMIT_USD",
                "GPU_IDLE_STOP_MINUTES",
            )
        },
    )
    w.restarts.clear()
    w.pod.statuses = [{"phase": "handover", "models_gb": 20.0}]
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    env = env_lines(w)
    assert env["RUNPOD_POD_ID"] == "pod9abcd" and env["GPU_GUARD_TERMINATE"] == "true"
    assert w.restarts[0] == "worker"


async def test_an_unexpected_error_after_creation_ends_the_session(w: World) -> None:
    """S2: e.g. git archive fails on the server: the pod must not keep running."""

    def broken() -> bytes:
        raise RuntimeError("git archive: dubious ownership")

    deps = w.deps()
    deps.code = broken
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), deps) == 1
    assert "Unexpected error: RuntimeError: git archive: dubious ownership" in w.text()
    assert_cleaned_up(w)


async def test_a_pod_without_a_price_ends_the_session(w: World) -> None:
    """S3: the guard can't count a pod whose price RunPod doesn't report."""
    w.runpod.price_missing = True
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "reports no price for the pod" in w.text()
    assert_cleaned_up(w)


async def test_two_starts_at_once_are_refused(w: World) -> None:
    """S6: a second terminal can't create a second pod while the first start runs."""
    lock = w.state_path.with_name("gpu-session.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("12345")
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "Another 'session start' is running" in w.text() and str(lock) in w.text()
    assert w.asked == [] and "create" not in w.runpod.calls
    assert lock.exists()  # not ours to remove


async def test_the_lock_is_released_after_start(w: World) -> None:
    w.answers = ["2.00", "no"]
    await gpu_session.start(w.cfg(), w.deps())
    assert not w.state_path.with_name("gpu-session.lock").exists()


async def test_end_without_an_answer_from_runpod_never_says_nothing_costs(w: World) -> None:
    w.runpod.pods_fail = True
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert "Could not ask RunPod" in w.text() and "Nothing costs money" not in w.text()


async def test_start_without_an_answer_about_leftovers_creates_nothing(w: World) -> None:
    w.runpod.pods_fail = True
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "Could not ask RunPod for leftover pods" in w.text()
    assert w.asked == [] and "create" not in w.runpod.calls


async def test_resume_while_ending_points_to_end(w: World) -> None:
    await stop_after(w, "ending")
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "It was being ended. Finish that:" in w.text() and "session end" in w.text()


async def test_end_while_creating_finds_the_pod_by_name(w: World) -> None:
    st = session_state.SessionState(
        session_id="s",
        step="creating",
        pod_name="omu-session-x",
        gpu_type_id=RTX,
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.902,
        limit_usd=2.0,
        created_at=NOW.isoformat(),
    )
    session_state.save(w.state_path, st)
    w.runpod.listed.append(PodState("pod7", "RUNNING", 0.89, None, None, name="omu-session-x"))
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "terminate pod7" in w.runpod.calls


# --- the independent review of D-117 ----------------------------------------------------------


@pytest.mark.parametrize("bad", ["<POD_ID>", "abc"])
async def test_end_refuses_a_pod_id_that_is_not_plausible_and_changes_nothing(
    w: World, bad: str
) -> None:
    """A wrong id answers 404, which used to read as "the pod is gone" with the real pod running."""
    text = ENV_BETWEEN.replace("RUNPOD_POD_ID=", f"RUNPOD_POD_ID={bad}")
    w.env.write_text(text)
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert w.env.read_text() == text and w.restarts == []
    assert "doesn't look like a pod id" in w.text() and "Session ended" not in w.text()
    assert not any(c.startswith("terminate") for c in w.runpod.calls) and bad not in w.text()


@pytest.mark.parametrize(
    "line",
    [
        'RUNPOD_POD_ID="manual123"',
        "RUNPOD_POD_ID='manual123'  # why",
        "export RUNPOD_POD_ID=manual123",
    ],
)
async def test_a_pod_id_is_read_as_the_app_reads_it(w: World, line: str) -> None:
    w.env.write_text(ENV_BETWEEN.replace("RUNPOD_POD_ID=", line))
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "terminate manual123" in w.runpod.calls


async def test_a_real_pod_left_alive_is_named_not_called_ended(w: World) -> None:
    """A plausible but mistyped id: 404, yet the account's list shows the real pod."""
    w.env.write_text(ENV_BETWEEN.replace("RUNPOD_POD_ID=", "RUNPOD_POD_ID=mistyped123"))
    w.runpod.terminated.append("mistyped123")
    w.runpod.listed.append(PodState("realpod123", "RUNNING", 0.89, None, None, name="by-hand"))
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    text = w.text()
    assert "RunPod still lists pod realpod123 (RUNNING)" in text and "NOTHING watches it" in text
    assert "Session ended" not in text and "terminate realpod123" not in w.runpod.calls


async def test_an_end_that_cannot_list_pods_says_so(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.runpod.pods_fail = True
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "check its console shows none running" in w.text()


async def test_a_stuck_orphan_is_really_guarded(w: World) -> None:
    """The guard only watches RUNPOD_POD_ID, so "keeps watching" must be made true."""
    w.runpod.listed.append(
        PodState("oldorphan1", "RUNNING", 0.89, None, None, name="omu-session-o")
    )
    w.runpod.gone_after = -1
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    env = env_lines(w)
    assert env["RUNPOD_POD_ID"] == "oldorphan1" and env["GPU_GUARD_TERMINATE"] == "true"
    assert w.restarts[0] == "worker" and "The guard keeps watching it." in w.text()


async def test_two_stuck_pods_name_the_one_nothing_watches(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.runpod.listed.append(
        PodState("oldorphan1", "RUNNING", 0.89, None, None, name="omu-session-o")
    )
    w.runpod.gone_after = -1
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert "Also still listed, and NOTHING watches it: oldorphan1" in w.text()
    assert env_lines(w)["RUNPOD_POD_ID"] == "pod9abcd"


async def test_a_failed_worker_restart_never_claims_the_guard_watches(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.runpod.gone_after = -1
    deps = w.deps()
    deps.restart = lambda unit: (unit != "worker", f"omu-{unit} failed")
    assert await gpu_session.end(w.cfg(), deps) == 1
    assert "NOTHING watches it" in w.text() and "The guard keeps watching" not in w.text()


async def test_a_pod_found_while_creating_is_kept_for_a_second_end(w: World) -> None:
    await stop_at_creating(w)
    w.runpod.gone_after = -1
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    state = session_state.load(w.state_path)
    assert state is not None and state.pod_id == "pod9abcd"
    w.runpod.pods_fail = True  # RunPod's list fails on the second try
    w.said.clear()
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert "Session ended" not in w.text() and "terminate pod9abcd" in w.runpod.calls


async def test_no_answer_and_no_known_pod_is_never_ended(w: World) -> None:
    await stop_at_creating(w, listed=False)
    state = session_state.load(w.state_path)
    assert state is not None
    state.step = "ending"
    session_state.save(w.state_path, state)
    w.runpod.pods_fail = True
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert "Session ended" not in w.text()


async def stop_at_creating(w: World, listed: bool = True) -> None:
    """A terminal closed while the create request was on its way."""
    state = session_state.SessionState(
        session_id="s",
        step="creating",
        pod_name="omu-session-s",
        gpu_type_id=RTX,
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.9,
        limit_usd=2.0,
        created_at=NOW.isoformat(),
        env_names=env_file.names(w.env),
    )
    session_state.save(w.state_path, state)
    if listed:
        w.runpod.listed.append(
            PodState("pod9abcd", "RUNNING", 0.89, None, None, name="omu-session-s")
        )


async def _guard_ended_then_manual(w: World) -> str:
    """The guard ended a one-click pod, nobody ran session end, and a manual session began."""
    await _ready_then_the_guard_terminates(w)
    key = "m" * 64
    env_file.update(w.env, {"RUNPOD_POD_ID": "manual123", "ACE_STEP_API_KEY": key})
    return key


async def test_a_stale_record_never_touches_a_manual_session(w: World) -> None:
    key = await _guard_ended_then_manual(w)
    before = w.env.read_text()
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert w.env.read_text() == before and env_lines(w)["ACE_STEP_API_KEY"] == key
    assert "terminate manual123" not in w.runpod.calls and session_state.load(w.state_path) is None
    assert "left alone" in w.text() and "Session ended" not in w.text()


async def test_start_refuses_on_top_of_a_manual_session(w: World) -> None:
    await _guard_ended_then_manual(w)
    before = w.env.read_text()
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert w.env.read_text() == before and "looks like a manual session" in w.text()


async def test_a_key_changed_since_the_session_began_is_not_emptied(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    key = "z" * 64
    env_file.update(w.env, {"ACE_STEP_API_KEY": key})
    await gpu_session.end(w.cfg(), w.deps())
    assert env_lines(w)["ACE_STEP_API_KEY"] == key


async def test_a_refused_create_puts_the_owners_key_back(w: World) -> None:
    key = "o" * 64
    text = ENV_BETWEEN.replace("ACE_STEP_API_KEY=", f"ACE_STEP_API_KEY={key}")
    w.env.write_text(text)
    w.runpod.create_error = RunPodError("no capacity", "rejected")
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert w.env.read_text() == text


async def test_end_before_anything_was_created_keeps_the_owners_key(w: World) -> None:
    key = "o" * 64
    text = ENV_BETWEEN.replace("ACE_STEP_API_KEY=", f"ACE_STEP_API_KEY={key}")
    w.env.write_text(text)
    state = session_state.SessionState(
        session_id="s",
        step="chosen",
        pod_name="omu-session-s",
        gpu_type_id=RTX,
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.9,
        limit_usd=2.0,
        created_at=NOW.isoformat(),
        env_names=env_file.names(w.env),
    )
    session_state.save(w.state_path, state)
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert w.env.read_text() == text and "no pod was created" in w.text()


async def test_the_progress_is_saved_before_the_key_is_written(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = env_file.update
    seen: list[str | None] = []

    def spy(path: Path, changes: dict[str, str | None]) -> None:
        if changes.get("ACE_STEP_API_KEY"):
            state = session_state.load(w.state_path)
            seen.append(state.step if state else None)
        real(path, changes)

    monkeypatch.setattr(gpu_session.env_file, "update", spy)
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    assert seen and seen[0] == "creating"


async def test_start_at_an_earlier_step_says_gone_without_waiting(w: World) -> None:
    await stop_after(w, "setup")
    w.runpod.terminated.append("pod9abcd")
    w.said.clear()
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "The pod is gone" in w.text() and "Continuing" not in w.text()


async def test_a_pod_reported_terminated_counts_as_gone(w: World) -> None:
    await _ready_then_the_guard_terminates(w)

    async def terminated(pod_id: str) -> PodState:
        return PodState(pod_id, "TERMINATED", 0.89, None, None)

    w.runpod.pod = terminated  # type: ignore[method-assign]
    await gpu_session.status(w.cfg(), w.deps())
    assert "Pod pod9abcd: gone (TERMINATED)" in w.text() and "Make songs" not in w.text()


async def test_an_answer_without_a_status_is_unknown_not_stopped(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    w.said.clear()

    async def blank(pod_id: str) -> PodState:
        return PodState(pod_id, "UNKNOWN", 0.89, None, None)

    w.runpod.pod = blank  # type: ignore[method-assign]
    await gpu_session.status(w.cfg(), w.deps())
    text = w.text()
    assert "isn't running" not in text and "Make songs" not in text and "can't be asked" in text


async def test_a_provider_line_the_file_never_had_is_not_left_behind(w: World) -> None:
    text = "".join(f"{x}\n" for x in ENV_BETWEEN.splitlines() if not x.startswith("STT_PROVIDER"))
    w.env.write_text(text)
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    await gpu_session.end(w.cfg(), w.deps())
    assert w.env.read_text() == text


async def test_a_record_from_older_code_keeps_the_idle_line(w: World) -> None:
    w.env.write_text(
        ENV_BETWEEN.replace("RUNPOD_POD_ID=", "RUNPOD_POD_ID=pod9abcd")
        + "GPU_IDLE_STOP_MINUTES=20\n"
    )
    state = session_state.SessionState(
        session_id="s",
        step="ready",
        pod_name="omu-session-s",
        gpu_type_id=RTX,
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.9,
        limit_usd=2.0,
        created_at=NOW.isoformat(),
        pod_id="pod9abcd",
    )
    session_state.save(w.state_path, state)
    w.runpod.listed.append(PodState("pod9abcd", "RUNNING", 0.89, None, None, name="omu-session-s"))
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert env_lines(w)["GPU_IDLE_STOP_MINUTES"] == "20"
    assert "can't be compared" in w.text()


async def test_white_space_after_a_value_is_no_false_warning(w: World) -> None:
    w.env.write_text(ENV_BETWEEN.replace("RUNPOD_POD_ID=", "RUNPOD_POD_ID= "))
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    await gpu_session.end(w.cfg(), w.deps())
    assert "the same as before the session" in w.text()


async def test_the_real_progress_file_holds_no_secret(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    raw = w.state_path.read_text()
    for secret in (KEY, "rp-fake", "ds-fake", "app-fake"):
        assert secret not in raw


def test_read_follows_the_rules_settings_use(tmp_path: Path) -> None:
    from dotenv import dotenv_values

    f = tmp_path / ".env"
    f.write_text(
        'A="x y"\nB=\'p\'  # c\nC=plain  # c\nD=    # only a comment\nE=\nexport F=g\nH="a #b"\n'
    )
    want = dotenv_values(f)
    for key in "ABCDEFH":
        assert env_file.read(f, key) == (want[key] or ""), key


def test_idle_below_one_is_refused_before_anything_runs() -> None:
    import subprocess
    import sys as _sys

    api = Path(__file__).resolve().parents[2]
    r = subprocess.run(
        [_sys.executable, "scripts/gpu.py", "session", "start", "--idle", "-5"],
        cwd=api,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert r.returncode == 2 and "--idle must be 1 or more" in r.stderr


async def test_an_id_from_runpod_outside_the_format_can_still_be_ended(w: World) -> None:
    """The format check catches a pasted placeholder; it must never stop a failure end."""
    odd = "Ab_Cd-123456"
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    env_file.update(w.env, {"RUNPOD_POD_ID": odd})
    state = session_state.load(w.state_path)
    assert state is not None
    state.pod_id = odd
    session_state.save(w.state_path, state)
    assert await gpu_session.end(w.cfg(), w.deps(), force=True) == 0
    assert f"terminate {odd}" in w.runpod.calls and "doesn't look like" not in w.text()


async def test_no_answer_on_a_resume_changes_nothing(w: World) -> None:
    await stop_after(w, "setup")
    before = w.env.read_text()

    async def down(pod_id: str) -> PodState:
        raise RunPodError("could not reach RunPod: ConnectTimeout", "unreachable")

    w.runpod.pod = down  # type: ignore[method-assign]
    w.said.clear()
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "can't be asked" in w.text() and "Ending the session" not in w.text()
    assert not any(c.startswith("terminate") for c in w.runpod.calls)
    assert w.env.read_text() == before


async def test_status_agrees_with_start_about_a_stopped_pod(w: World) -> None:
    await stop_after(w, "setup")
    w.runpod.terminated.append("pod9abcd")
    w.runpod.gone_after = -1
    w.said.clear()
    await gpu_session.status(w.cfg(), w.deps())
    assert "isn't running" in w.text() and "Next: Put .env back" in w.text()


async def test_a_stale_session_whose_pod_is_gone_closes_its_record(w: World) -> None:
    await _guard_ended_then_manual(w)
    w.ended.clear()
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert w.ended == ["pod9abcd"]


async def test_a_stale_session_runpod_cannot_confirm_changes_nothing(w: World) -> None:
    await _guard_ended_then_manual(w)
    before = w.env.read_text()

    async def down(pod_id: str) -> PodState:
        raise RunPodError("could not reach RunPod: ConnectTimeout", "unreachable")

    w.runpod.pod = down  # type: ignore[method-assign]
    assert await gpu_session.end(w.cfg(), w.deps()) == 1
    assert w.env.read_text() == before and session_state.load(w.state_path) is not None


async def test_a_stale_session_with_its_pod_alive_terminates_only_that_pod(w: World) -> None:
    w.answers = list(GO)
    await gpu_session.start(w.cfg(), w.deps())
    env_file.update(w.env, {"RUNPOD_POD_ID": "manual123"})
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert "terminate pod9abcd" in w.runpod.calls and "terminate manual123" not in w.runpod.calls


async def test_a_different_idle_on_resume_still_restores_the_first_value(w: World) -> None:
    text = ENV_BETWEEN + "GPU_IDLE_STOP_MINUTES=20\n"
    w.env.write_text(text)
    await stop_after(w, "setup")
    assert await gpu_session.start(w.cfg(idle_minutes=7), w.deps()) == 0
    assert env_lines(w)["GPU_IDLE_STOP_MINUTES"] == "7"
    await gpu_session.end(w.cfg(), w.deps())
    assert w.env.read_text() == text


@pytest.mark.parametrize("before", [None, "off"])
async def test_a_session_turns_the_voice_on_and_puts_it_back(w: World, before: str | None) -> None:
    """D-162: VOICE_PROVIDER=gpu during a session; afterwards back to off, or no line at all."""
    if before is not None:
        w.env.write_text(ENV_BETWEEN + f"VOICE_PROVIDER={before}\n")
    original = w.env.read_text()
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert env_lines(w)["VOICE_PROVIDER"] == "gpu"
    w.runpod.gone_after = 0
    await gpu_session.end(w.cfg(), w.deps(), force=True)
    assert w.env.read_text() == original


async def test_a_failed_start_shows_the_pods_last_20_log_lines(w: World) -> None:
    """S1 retry, 2026-12-12: 'Problem: ACE-Step did not start:' and nothing more. Every line the
    pod sends (its last 20, keys already blanked there) is shown and kept in the session's notes."""
    lines = [f"model download: line {i}" for i in range(1, 20)] + [
        "model download: ValueError: Fast download using 'hf_transfer' is enabled"
    ]
    w.pod.statuses = [
        {"phase": "setup", "models_gb": 0},
        {"phase": "failed", "detail": "ACE-Step did not start", "exit_code": 1, "log_tail": lines},
    ]
    w.checks.healthy = False
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    text = w.text()
    assert "Problem: ACE-Step did not start (exit 1). The pod's last 20 log lines:" in text
    assert all(line in text for line in lines)
    record = next(w.state_path.parent.glob("*.done.json")).read_text()
    assert "hf_transfer" in record and "model download: line 1" in record
    assert_cleaned_up(w)


async def test_a_failure_without_log_lines_says_so(w: World) -> None:
    w.pod.statuses = [
        {"phase": "setup", "models_gb": 0},
        {"phase": "failed", "detail": "ACE-Step did not start", "exit_code": 1, "log_tail": []},
    ]
    w.checks.healthy = False
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "ACE-Step did not start (exit 1); the pod sent no log lines" in w.text()


async def test_the_pod_and_its_session_are_recorded_the_moment_it_is_created(w: World) -> None:
    """S1 2026-12-12: a pod that failed before the guard's first check was recorded only by
    `session end`, created and terminated at the same minute; its time was never counted (D-168)."""
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert len(w.recorded) == 1
    pod_id, created, rate = w.recorded[0]
    assert pod_id == "pod9abcd" and created <= NOW
    assert rate == pytest.approx(w.runpod.cost)  # the GPU rate, as the guard counts it


async def test_a_failed_record_never_stops_the_session(w: World) -> None:
    w.answers = list(GO)
    w.record_fails = True
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "the guard records it at its first check" in w.text()
