"""Two idle clocks (S2 2026-12-17, D-170): the server's guard (the session's --idle) and the pod's
own watchdog (the backstop). `gpu.py health` names both so the pod's 30 minutes isn't read as the
guard's 10."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from omu.services.gpu_control import guard_idle_line
from omu.services.gpu_spend import IdleState

NOW = datetime(2026, 12, 17, 11, 38, tzinfo=UTC)


def test_the_guard_line_says_when_and_that_checks_come_every_5_minutes() -> None:
    idle = IdleState(10, False, False, NOW + timedelta(minutes=7))
    line = guard_idle_line(idle, NOW, interval_minutes=5)
    assert line == (
        "Guard idle stop (server): in 7 min, at 11:45 UTC (10 min after the last GPU work; "
        "the guard checks every 5 min, so up to 5 min later). It acts first."
    )


def test_the_guard_line_while_work_is_queued_or_running() -> None:
    line = guard_idle_line(IdleState(10, False, True, None), NOW, interval_minutes=5)
    assert line == "Guard idle stop (server): on hold, GPU work is queued or running."


def test_the_guard_line_in_the_setup_grace() -> None:
    idle = IdleState(45, True, False, NOW + timedelta(minutes=40))
    line = guard_idle_line(idle, NOW, interval_minutes=5)
    assert line.startswith("Guard idle stop (server): in 40 min, at 12:18 UTC (setup grace: 45 min")


def test_the_guard_line_when_due() -> None:
    idle = IdleState(10, False, False, NOW - timedelta(minutes=1))
    line = guard_idle_line(idle, NOW, interval_minutes=5)
    assert line.startswith("Guard idle stop (server): due now; it acts at its next check")


def test_without_a_session_record() -> None:
    assert guard_idle_line(None, NOW, interval_minutes=5) == (
        "Guard idle stop (server): no open session record, so the guard isn't counting idle time."
    )
