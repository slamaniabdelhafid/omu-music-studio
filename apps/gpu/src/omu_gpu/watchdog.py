"""Idle stop, part 1 of 3 (D-059, D-062): the pod stops itself when nobody uses it.

Every minute: if no job is queued or running and nothing has called the service for
`idle_stop_minutes`, or the session is older than `max_session_minutes`, stop the pod once,
first through RunPod's REST API v2 with the pod-scoped key RunPod puts on every pod (D-147:
REST v1 was retired on 2026-11-15, and runpodctl up to 3.0.x still called it), then with
runpodctl. The stop commands
are tried in order until one succeeds (D-074): `runpodctl stop pod $RUNPOD_POD_ID` (the 1.x form;
the pod's runpodctl was 1.14.15 in session 1), then `runpodctl pod stop $RUNPOD_POD_ID` (the 3.x
form in RunPod's current docs). RunPod doesn't document whether that key may stop its own pod,
so a failure is expected to be possible: every attempt's exit code and message (any key value
redacted) is logged and published in /v1/status as `stop_failed`, which the server's guard reads
and answers by stopping the pod through RunPod's API (the fallback). Also sweeps temp files past
their TTL.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable, Sequence

from omu_gpu.blobs import BlobStore
from omu_gpu.jobs import JobManager

log = logging.getLogger("omu_gpu.watchdog")
# (exit code, combined output). 127 = runpodctl not found.
Runner = Callable[[list[str]], Awaitable[tuple[int, str]]]


async def run_command(cmd: list[str]) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
    except FileNotFoundError:
        return 127, f"{cmd[0]}: command not found on the pod"
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
    return proc.returncode or 0, out.decode(errors="replace")


def redact(text: str) -> str:
    """Never let a key reach a log: blank out the values of the pod's key variables."""
    for name in ("RUNPOD_API_KEY", "OMU_GPU_API_KEY", "ACESTEP_API_KEY"):
        value = os.environ.get(name)
        if value and len(value) >= 8:
            text = text.replace(value, "[redacted]")
    return text.strip()[-300:]


class Watchdog:
    def __init__(
        self,
        jobs: JobManager,
        blobs: BlobStore,
        *,
        idle_stop_minutes: int,
        max_session_minutes: int,
        stop_commands: Sequence[tuple[str, ...]],
        job_ttl_s: int,
        runner: Runner = run_command,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.jobs, self.blobs = jobs, blobs
        self.idle_s = idle_stop_minutes * 60
        self.max_s = max_session_minutes * 60
        self.stop_commands = tuple(stop_commands)
        self.job_ttl_s = job_ttl_s
        self.runner = runner
        self.clock = clock
        self.started = clock()
        self.stop_requested: str | None = None
        self.stop_failed: str | None = None  # read by the PC's guard, which then stops the pod

    def seconds_until_idle_stop(self) -> float:
        if self.jobs.busy:
            return float(self.idle_s)
        return max(0.0, self.idle_s - (self.clock() - self.jobs.last_activity))

    def reason_to_stop(self) -> str | None:
        if self.clock() - self.started >= self.max_s:
            return f"session reached {self.max_s // 60} minutes"
        if not self.jobs.busy and self.clock() - self.jobs.last_activity >= self.idle_s:
            return f"idle for {self.idle_s // 60} minutes"
        return None

    async def tick(self) -> str | None:
        self.jobs.sweep(self.job_ttl_s)
        self.blobs.sweep(self.job_ttl_s, keep=self.jobs.live_inputs())
        reason = self.reason_to_stop()
        if reason and self.stop_requested is None:
            self.stop_requested = reason
            failures: list[str] = []
            code = -1
            for template in self.stop_commands:
                cmd = [os.path.expandvars(part) for part in template]
                try:
                    code, output = await self.runner(cmd)
                except Exception as exc:
                    code, output = -1, f"{type(exc).__name__}: {exc}"
                if code == 0:
                    log.warning(
                        "watchdog.stopping_pod reason=%s via=%s", reason, " ".join(template)
                    )
                    break
                failures.append(f"`{' '.join(template)}` exited with {code}: {redact(output)}")
                log.warning("watchdog.stop_attempt_failed %s", failures[-1])
            if code != 0:
                self.stop_failed = "; then ".join(failures)
                self.stop_requested = f"{reason}; stop command failed (exit code {code})"
                log.error("watchdog.stop_failed %s", self.stop_failed)
        return reason

    async def run_forever(self, every_s: float = 60.0) -> None:
        while True:
            await asyncio.sleep(every_s)
            await self.tick()
