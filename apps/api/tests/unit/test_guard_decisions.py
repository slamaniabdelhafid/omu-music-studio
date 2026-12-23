"""The guard's decision table (docs/gpu-guard-decision-table.md, D-115), row by row, on the pure
`decide` and `idle_state`. Rows 9 and 11 ("never while a song is queued or running") first."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omu.config import Settings
from omu.services.gpu_spend import decide, idle_state

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def st(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_secret_key": "x" * 40,
        "gpu_idle_stop_minutes": 30,
        "gpu_setup_idle_minutes": 45,
        "gpu_max_session_minutes": 180,
        "gpu_session_cap_grace_minutes": 15,
        "gpu_guard_interval_minutes": 5,
        "spend_cap_usd": 20,
    }
    return Settings(_env_file=None, **(base | kw))


def run(
    *,
    started_min_ago: float,
    last_song_min_ago: float | None,
    failed_min_ago: float | None = None,
    queued: bool = False,
    running: bool = False,
    spend: float = 3.0,
    rate: float = 0.89,
    settings: Settings | None = None,
) -> str | None:
    """The decision's reason, or None when the pod keeps running. `last_song_min_ago`: the newest
    SUCCEEDED song; `failed_min_ago`: a newer song that failed (it moves the idle clock only)."""
    success = None if last_song_min_ago is None else NOW - timedelta(minutes=last_song_min_ago)
    failed = None if failed_min_ago is None else NOW - timedelta(minutes=failed_min_ago)
    d = decide(
        session_started=NOW - timedelta(minutes=started_min_ago),
        last_gpu_activity=max(filter(None, [success, failed]), default=None),
        last_success=success,
        gpu_work_active=queued or running,
        song_running=running,
        spend_total=spend,
        hourly_rate=rate,
        now=NOW,
        settings=settings or st(),
    )
    assert d.stop == (d.reason is not None)
    return d.reason


# --- Rows 9 and 11: never for idleness while a song is queued or running --------------------


@pytest.mark.parametrize("song", ["queued", "running"])
@pytest.mark.parametrize("idle_for", [31, 60, 170])
def test_never_idle_stopped_while_a_song_is_queued_or_running(song: str, idle_for: int) -> None:
    queued, running = song == "queued", song == "running"
    # after this session's first song (the 30-minute limit) ...
    assert (
        run(started_min_ago=175, last_song_min_ago=idle_for, queued=queued, running=running) is None
    )
    # ... and during the setup grace (the 45-minute limit)
    started = min(idle_for, 175)
    assert (
        run(started_min_ago=started, last_song_min_ago=None, queued=queued, running=running) is None
    )


def test_idle_after_the_first_song_stops_at_30_minutes() -> None:
    assert run(started_min_ago=100, last_song_min_ago=29) is None
    assert run(started_min_ago=100, last_song_min_ago=30) == "idle_pc"
    assert run(started_min_ago=100, last_song_min_ago=31) == "idle_pc"


def test_the_idle_limit_can_be_set_per_session() -> None:
    longer = st(gpu_idle_stop_minutes=60)
    assert run(started_min_ago=100, last_song_min_ago=45, settings=longer) is None
    assert run(started_min_ago=100, last_song_min_ago=60, settings=longer) == "idle_pc"


# --- Row 10 / Q2: the setup grace is per session -------------------------------------------


def test_the_setup_grace_waits_45_minutes_before_this_sessions_first_song() -> None:
    assert run(started_min_ago=31, last_song_min_ago=None) is None
    assert run(started_min_ago=44, last_song_min_ago=None) is None
    assert run(started_min_ago=45, last_song_min_ago=None) == "idle_pc"


def test_a_song_from_an_earlier_session_does_not_end_this_sessions_grace() -> None:
    # "Luna en la Playa" finished days ago: this new session still gets its setup time.
    assert run(started_min_ago=40, last_song_min_ago=3 * 24 * 60) is None
    assert run(started_min_ago=45, last_song_min_ago=3 * 24 * 60) == "idle_pc"


def test_the_grace_ends_when_this_sessions_first_song_finishes() -> None:
    # Session 40 minutes old, its first song finished 30 minutes ago: the normal 30 applies.
    assert run(started_min_ago=40, last_song_min_ago=30) == "idle_pc"
    assert run(started_min_ago=40, last_song_min_ago=29) is None


def test_a_longer_idle_override_also_lengthens_the_grace() -> None:
    long = st(gpu_idle_stop_minutes=60)
    assert run(started_min_ago=50, last_song_min_ago=None, settings=long) is None
    assert run(started_min_ago=60, last_song_min_ago=None, settings=long) == "idle_pc"


def test_idle_state_reports_what_the_app_shows() -> None:
    s = st()
    grace = idle_state(
        session_started=NOW - timedelta(minutes=10),
        last_gpu_activity=None,
        last_success=None,
        gpu_work_active=False,
        settings=s,
    )
    assert grace.grace and not grace.held and grace.limit_minutes == 45
    assert grace.stop_at == NOW + timedelta(minutes=35)
    held = idle_state(
        session_started=NOW - timedelta(minutes=10),
        last_gpu_activity=None,
        last_success=None,
        gpu_work_active=True,
        settings=s,
    )
    assert held.held and held.stop_at is None
    after = idle_state(
        session_started=NOW - timedelta(minutes=60),
        last_gpu_activity=NOW - timedelta(minutes=5),
        last_success=NOW - timedelta(minutes=5),
        gpu_work_active=False,
        settings=s,
    )
    assert not after.grace and after.limit_minutes == 30
    assert after.stop_at == NOW + timedelta(minutes=25)


def test_a_failed_song_does_not_end_the_setup_grace() -> None:
    """Review of D-115: a song queued while the models were still loading can fail; only a
    SUCCEEDED song ends this session's grace. The failure still restarts the idle clock."""
    assert run(started_min_ago=50, last_song_min_ago=None, failed_min_ago=31) is None
    assert run(started_min_ago=50, last_song_min_ago=None, failed_min_ago=44) is None
    assert run(started_min_ago=50, last_song_min_ago=None, failed_min_ago=45) == "idle_pc"


def test_a_failed_song_after_a_success_uses_the_normal_limit() -> None:
    assert run(started_min_ago=90, last_song_min_ago=60, failed_min_ago=29) is None
    assert run(started_min_ago=90, last_song_min_ago=60, failed_min_ago=30) == "idle_pc"


def test_a_song_finished_exactly_at_the_session_start_belongs_to_the_earlier_session() -> None:
    assert run(started_min_ago=40, last_song_min_ago=40) is None  # still in the grace
    assert run(started_min_ago=45, last_song_min_ago=45) == "idle_pc"


# --- Row 7 / Q1: the budget cap always wins, even mid-song ---------------------------------


@pytest.mark.parametrize(("queued", "running"), [(False, False), (True, False), (False, True)])
def test_the_budget_cap_stops_even_mid_song(queued: bool, running: bool) -> None:
    # 19.95 + 0.89 x 5/60 = 20.02 >= 20: the next interval would pass the cap.
    reason = run(
        started_min_ago=20, last_song_min_ago=None, spend=19.95, queued=queued, running=running
    )
    assert reason == "budget"


def test_the_budget_cap_looks_one_interval_ahead() -> None:
    assert run(started_min_ago=20, last_song_min_ago=None, spend=19.90) is None  # 19.97
    assert run(started_min_ago=20, last_song_min_ago=None, spend=19.93) == "budget"  # 20.004


def test_the_budget_cap_wins_over_the_session_cap_grace() -> None:
    assert run(started_min_ago=185, last_song_min_ago=None, running=True, spend=19.99) == "budget"


# --- Row 8 / Q1: the session cap waits up to 15 minutes for a RUNNING song only ------------


def test_the_session_cap_stops_an_idle_or_queued_session_at_180_minutes() -> None:
    assert run(started_min_ago=179, last_song_min_ago=2) is None
    assert run(started_min_ago=180, last_song_min_ago=2) == "session_cap"
    # A song that is only queued doesn't count.
    assert run(started_min_ago=180, last_song_min_ago=2, queued=True) == "session_cap"


def test_the_session_cap_lets_a_running_song_finish_for_up_to_15_minutes() -> None:
    assert run(started_min_ago=180, last_song_min_ago=None, running=True) is None
    assert run(started_min_ago=194, last_song_min_ago=None, running=True) is None
    assert run(started_min_ago=195, last_song_min_ago=None, running=True) == "session_cap"
    assert run(started_min_ago=240, last_song_min_ago=None, running=True) == "session_cap"


def test_no_session_cap_grace_when_it_is_set_to_zero() -> None:
    strict = st(gpu_session_cap_grace_minutes=0)
    assert run(started_min_ago=180, last_song_min_ago=None, running=True, settings=strict) == (
        "session_cap"
    )


# --- Row 12: otherwise keep running ---------------------------------------------------------


def test_a_fresh_session_keeps_running() -> None:
    assert run(started_min_ago=1, last_song_min_ago=None) is None


# --- Row 7b (D-116): the owner's limit for this session, as strict as the budget cap -------


@pytest.mark.parametrize(("queued", "running"), [(False, False), (True, False), (False, True)])
def test_the_session_limit_stops_even_mid_song(queued: bool, running: bool) -> None:
    limit = st(gpu_session_limit_usd=1.50)

    # 0.90/h, plus one more 5-minute interval: 94 min -> 1.485 (under), 96 min -> 1.515.
    # A song finished 2 minutes ago, so the idle stop is far away: only the limit can act.
    def at(minutes: int) -> str | None:
        return run(
            started_min_ago=minutes,
            last_song_min_ago=2,
            queued=queued,
            running=running,
            rate=0.90,
            settings=limit,
        )

    assert at(94) is None  # 1.485
    assert at(96) == "session_limit"  # 1.515: clear of float rounding at exactly 1.50


def test_without_a_session_limit_only_the_other_rows_apply() -> None:
    assert run(started_min_ago=170, last_song_min_ago=None, running=True, rate=0.90) is None


def test_the_budget_cap_comes_before_the_session_limit() -> None:
    both = st(gpu_session_limit_usd=1.0)
    assert (
        run(started_min_ago=100, last_song_min_ago=None, spend=19.99, rate=0.90, settings=both)
        == "budget"
    )


# --- D-146: GPU work the pod reports (the bench, batch stems, Studio separation) -------------


def _decide_with_pod(
    *, started_min_ago: float, pod_work_min_ago: float | None, pod_busy: bool
) -> str | None:
    d = decide(
        session_started=NOW - timedelta(minutes=started_min_ago),
        last_gpu_activity=None,
        last_success=None,
        gpu_work_active=False,
        song_running=False,
        spend_total=3.0,
        hourly_rate=0.89,
        now=NOW,
        settings=st(),
        pod_last_work=None
        if pod_work_min_ago is None
        else NOW - timedelta(minutes=pod_work_min_ago),
        pod_busy=pod_busy,
    )
    return d.reason


def test_work_the_pod_reports_moves_the_idle_clock() -> None:
    # No song ever ran: the 45-minute setup grace applies, counted from the pod's last work.
    assert _decide_with_pod(started_min_ago=100, pod_work_min_ago=10, pod_busy=False) is None
    assert _decide_with_pod(started_min_ago=100, pod_work_min_ago=46, pod_busy=False) == "idle_pc"
    assert _decide_with_pod(started_min_ago=100, pod_work_min_ago=None, pod_busy=False) == "idle_pc"


def test_a_job_running_on_the_pod_holds_the_idle_stop() -> None:
    assert _decide_with_pod(started_min_ago=100, pod_work_min_ago=90, pod_busy=True) is None


def test_the_pods_work_never_holds_the_session_cap_or_the_budget() -> None:
    d = decide(
        session_started=NOW - timedelta(minutes=200),
        last_gpu_activity=None,
        last_success=None,
        gpu_work_active=False,
        song_running=False,
        spend_total=3.0,
        hourly_rate=0.89,
        now=NOW,
        settings=st(),
        pod_last_work=NOW,
        pod_busy=True,
    )
    assert d.reason == "session_cap"


def test_the_pods_report_is_read_safely() -> None:
    from omu.services.gpu_spend import pod_activity

    assert pod_activity({"queue": {"queued": 0, "running": 1}, "last_work_age_s": 30}, NOW) == (
        True,
        NOW - timedelta(seconds=30),
    )
    assert pod_activity({"queue": {"queued": 0, "running": 0}}, NOW) == (False, None)  # older pod
    assert pod_activity({"last_work_age_s": "x"}, NOW) == (False, None)
    assert pod_activity(None, NOW) == (False, None)
