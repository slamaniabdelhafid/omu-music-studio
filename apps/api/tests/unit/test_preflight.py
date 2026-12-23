"""`gpu.py preflight` (D-062): local, read-only, names and lengths only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from omu.config import Settings
from omu.services import preflight as preflight_mod
from omu.services.preflight import env_names, free_ram_gb, preflight

GOOD_KEY = "k" * 43


def settings(tmp_path: Path, **kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_secret_key": "x" * 40,
        "ace_step_api_key": SecretStr(GOOD_KEY),
        "runpod_api_key": SecretStr("rp-secret-value"),
        "local_storage_dir": tmp_path / "storage",
        "gpu_spool_dir": tmp_path / "spool",
        "llm_provider": "anthropic",
        "llm_model": "deepseek-v4-pro",
        "anthropic_api_key": SecretStr("ds"),
        "gpu_guard_terminate": True,  # as a session sets it (D-115)
    }
    return Settings(_env_file=None, **(base | kw))  # type: ignore[call-arg]


def env(tmp_path: Path, text: str = "A=1\nB=2\n") -> Path:
    p = tmp_path / ".env"
    p.write_text(text)
    return p


def run(tmp_path: Path, **kw: Any) -> tuple[list[str], list[str], list[str], str]:
    stage = kw.pop("stage", "before")
    platform = kw.pop("platform", "win32")
    env_text = kw.pop("env_text", "A=1\nB=2\n")
    r = preflight(
        settings(tmp_path, **kw),
        env(tmp_path, env_text),
        stage=stage,
        ram_gb=4.0,
        runpodctl=("C:/Tools/runpodctl/runpodctl.exe", "3.0.1"),
        platform=platform,
    )
    return r.ok, r.warn, r.fail, "\n".join(r.lines())


def test_ready_before_the_pod_exists(tmp_path: Path) -> None:
    ok, warn, fail, text = run(tmp_path)
    assert fail == []
    assert "ACE_STEP_API_KEY set, 43 characters (>= 32)" in ok
    assert any("runpodctl 3.0.1" in x for x in ok)
    assert any("RUNPOD_POD_ID not set" in x for x in warn)
    assert text.endswith("Preflight: ready, with warnings (0 fail, 2 warn).")


def test_the_pause_is_reported_by_name(tmp_path: Path) -> None:
    """The GPU paused (D-064): pod id, URL and RunPod key all blank. Named lines, no crash."""
    _, warn, fail, text = run(
        tmp_path, runpod_pod_id="", ace_step_base_url="", runpod_api_key=SecretStr("")
    )
    assert fail == ["RUNPOD_API_KEY not set"]
    assert any("RUNPOD_POD_ID not set" in w for w in warn)
    assert any("ACE_STEP_BASE_URL not set" in w for w in warn)
    assert text.endswith("Preflight: not ready (1 fail, 2 warn).")


def test_values_are_never_printed(tmp_path: Path) -> None:
    *_, text = run(tmp_path)
    assert GOOD_KEY not in text and "rp-secret-value" not in text


def test_problems_are_named(tmp_path: Path) -> None:
    _, _, fail, _ = run(
        tmp_path,
        ace_step_api_key=SecretStr("short"),
        runpod_api_key=SecretStr(""),
        env_text="A=1\nB=2\nA=3\n# A=4 is a comment\n",
        music_provider="ace_step",
    )
    assert "ACE_STEP_API_KEY too short (needs >= 32)" in fail
    assert "RUNPOD_API_KEY not set" in fail
    assert "duplicate keys in .env: A" in fail
    assert any(f.startswith("MUSIC_PROVIDER=ace_step, but the runbook expects mock") for f in fail)


def test_the_gpu_stage_expects_the_switches_and_a_matching_url(tmp_path: Path) -> None:
    gpu = {
        "music_provider": "ace_step",
        "separation_provider": "demucs",
        "stt_provider": "faster_whisper",
        "runpod_pod_id": "abc123xyz",
    }
    _, _, fail, _ = run(
        tmp_path, stage="gpu", ace_step_base_url="https://abc123xyz-8000.proxy.runpod.net", **gpu
    )
    assert fail == []
    _, _, fail, _ = run(
        tmp_path, stage="gpu", ace_step_base_url="https://other999-8000.proxy.runpod.net", **gpu
    )
    assert "ACE_STEP_BASE_URL's pod id differs from RUNPOD_POD_ID" in fail


@pytest.mark.parametrize("stage", ["before", "gpu"])
@pytest.mark.parametrize(
    "bad", ["<POD_ID>", "POD_ID", "abc", "ABC123XYZ456", "abc 123 xyz", "a" * 33]
)
def test_a_pod_id_that_is_not_plausible_is_refused(tmp_path: Path, stage: str, bad: str) -> None:
    """2026-11-05/06: the literal text <POD_ID> was pasted and the guard paused 60 minutes."""
    _, _, fail, text = run(tmp_path, stage=stage, runpod_pod_id=bad)
    assert any(f.startswith("RUNPOD_POD_ID doesn't look like a pod id") for f in fail)
    assert "RUNPOD_POD_ID set" not in text
    assert "<POD_ID>" not in text  # a value is never echoed


def test_a_leftover_progress_file_is_named(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "gpu-session.json").write_text("{}")
    _, warn, _, _ = run(tmp_path)
    assert any("progress file exists" in w for w in warn)


def test_real_pod_ids_pass_the_format_check(tmp_path: Path) -> None:
    ok, _, fail, _ = run(tmp_path, runpod_pod_id="wt4o5a3wf4fa3g")  # the pod of D-110
    assert "RUNPOD_POD_ID set" in ok and not any("RUNPOD_POD_ID" in f for f in fail)


def test_an_empty_gpu_key_before_a_session_is_explained_not_failed(tmp_path: Path) -> None:
    """A one-click session leaves ACE_STEP_API_KEY empty (D-117); the message says so plainly."""
    _, warn, fail, _ = run(tmp_path, ace_step_api_key=SecretStr(""))
    assert not any("ACE_STEP_API_KEY" in f for f in fail)
    assert any("normal after a one-click session" in w for w in warn)


def test_an_empty_gpu_key_still_fails_at_the_gpu_stage(tmp_path: Path) -> None:
    _, _, fail, _ = run(tmp_path, stage="gpu", ace_step_api_key=SecretStr(""))
    assert "ACE_STEP_API_KEY not set (needs >= 32)" in fail


def test_missing_runpodctl_and_low_ram(tmp_path: Path) -> None:
    r = preflight(settings(tmp_path), env(tmp_path), ram_gb=0.7, runpodctl=(None, None))
    assert "runpodctl not found on PATH (needed for `runpodctl send`)" in r.fail
    assert any(w.startswith("0.7 GB RAM free") for w in r.warn)


def test_env_names_reads_names_only(tmp_path: Path) -> None:
    p = env(tmp_path, "export A=1\n  B = 2\n#C=3\nnot a line\nD=\n")
    assert env_names(p) == ["A", "B", "D"]


# --- On the Linux server (D-069) ---


def test_linux_reads_free_ram_from_proc_meminfo(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:  8000000 kB\nMemFree:  1000000 kB\nMemAvailable:  5242880 kB\n")
    assert free_ram_gb("linux", meminfo) == 5.0
    assert free_ram_gb("linux", tmp_path / "missing") is None
    meminfo.write_text("MemTotal:  8000000 kB\n")
    assert free_ram_gb("linux", meminfo) is None


@pytest.mark.parametrize(("mode", "verdict"), [(0o600, "ok"), (0o400, "ok"), (0o644, "fail")])
def test_linux_requires_a_private_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int, verdict: str
) -> None:
    monkeypatch.setattr(preflight_mod, "file_mode", lambda _p: mode)
    ok, _, fail, _ = run(tmp_path, platform="linux")
    if verdict == "ok":
        assert f".env is mode {mode:03o} (owner only)" in ok and fail == []
    else:
        assert fail == [".env is mode 644: other users can read it; run chmod 600 .env"]


def test_windows_skips_the_mode_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_stat(_p: Path) -> int:
        raise AssertionError("no POSIX mode check on Windows")

    monkeypatch.setattr(preflight_mod, "file_mode", no_stat)
    _, _, fail, _ = run(tmp_path, platform="win32")
    assert fail == []


def test_linux_runpodctl_path_is_reported(tmp_path: Path) -> None:
    r = preflight(
        settings(tmp_path),
        env(tmp_path),
        ram_gb=4.0,
        runpodctl=("/usr/local/bin/runpodctl", "3.0.1"),
        platform="linux",
    )
    assert "runpodctl 3.0.1 at /usr/local/bin/runpodctl" in r.ok


def test_the_idle_stop_and_terminate_are_explained(tmp_path: Path) -> None:
    """D-115: preflight says when the idle stop comes, and warns while the guard only stops."""
    common: dict[str, Any] = {"ram_gb": 4.0, "runpodctl": ("/x/runpodctl", "3.0.1")}
    off = preflight(
        settings(tmp_path, gpu_guard_terminate=False, runpod_pod_id="pod9abcd"),
        env(tmp_path),
        platform="win32",
        **common,
    )
    assert any(
        "Idle stop: 45 min until this session's first song finishes, then 30 min" in o
        for o in off.ok
    )
    assert any("GPU_GUARD_TERMINATE is off" in w for w in off.warn)
    on = preflight(
        settings(tmp_path, gpu_guard_terminate=True), env(tmp_path), platform="win32", **common
    )
    assert any("GPU_GUARD_TERMINATE=true" in o for o in on.ok)
    assert not any("GPU_GUARD_TERMINATE" in w for w in on.warn)


def test_an_old_setup_flag_in_env_is_named(tmp_path: Path) -> None:
    """GPU_SETUP_SESSION is gone (D-115): a line left in .env is pointed out, never an error."""
    common: dict[str, Any] = {"ram_gb": 4.0, "runpodctl": ("/x/runpodctl", "3.0.1")}
    old = preflight(
        settings(tmp_path),
        env(tmp_path, "A=1\nGPU_SETUP_SESSION=true\n"),
        platform="win32",
        **common,
    )
    assert any("GPU_SETUP_SESSION is no longer used" in w for w in old.warn)
    clean = preflight(settings(tmp_path), env(tmp_path), platform="win32", **common)
    assert not any("GPU_SETUP_SESSION" in w for w in clean.warn)


def test_unknown_charges_fail_with_the_fix(tmp_path: Path) -> None:
    """D-115, Q3: no pod while a charge can't be priced; the message says how to settle it."""
    common: dict[str, Any] = {"ram_gb": 4.0, "runpodctl": ("/x/runpodctl", "3.0.1")}
    charge = "pod abc: 0.3 h stopped but not terminated, rate unknown"
    r = preflight(
        settings(tmp_path), env(tmp_path), platform="win32", unknown_charges=(charge,), **common
    )
    [fail] = [f for f in r.fail if "Unknown charge" in f]
    assert charge in fail
    assert "STOPPED_POD_USD_PER_HOUR=0" in fail and "gpu.py reconcile" in fail


def test_preflight_fails_when_it_cannot_check_unknown_charges(tmp_path: Path) -> None:
    """Review of D-115: without the database, unknown charges can't be checked; say so."""
    common: dict[str, Any] = {"ram_gb": 4.0, "runpodctl": ("/x/runpodctl", "3.0.1")}
    r = preflight(
        settings(tmp_path), env(tmp_path), platform="win32", unknown_charges=None, **common
    )
    assert any("unknown charges were NOT checked" in f for f in r.fail)


def test_the_llm_line_names_who_answers_not_just_the_client_type(tmp_path: Path) -> None:
    """Workers log llm='anthropic' (the client type); the host says who answers."""
    ok, _, _, _ = run(tmp_path, anthropic_base_url="https://api.deepseek.com/anthropic")
    assert any(o.startswith("LLM: DeepSeek (api.deepseek.com)") for o in ok)
    ok, _, _, _ = run(tmp_path, anthropic_base_url=None)
    assert any(o.startswith("LLM: Anthropic (api.anthropic.com)") for o in ok)


def test_terminate_off_between_sessions_is_normal_not_a_warning(tmp_path: Path) -> None:
    """`session end` removes GPU_GUARD_TERMINATE and the pod id; preflight between sessions must
    not warn about it (owner's S1 report, 2026-12-12, D-168). With a pod, it still warns."""
    common: dict[str, Any] = {"ram_gb": 4.0, "runpodctl": ("/x/runpodctl", "3.0.1")}
    between = preflight(
        settings(tmp_path, gpu_guard_terminate=False, runpod_pod_id=""),
        env(tmp_path),
        platform="win32",
        **common,
    )
    assert not any("GPU_GUARD_TERMINATE" in w for w in between.warn)
    assert any("GPU_GUARD_TERMINATE is off: normal between sessions" in o for o in between.ok)
    pod = preflight(
        settings(tmp_path, gpu_guard_terminate=False, runpod_pod_id="pod9abcd"),
        env(tmp_path),
        platform="win32",
        **common,
    )
    assert any("GPU_GUARD_TERMINATE is off" in w for w in pod.warn)


def test_a_model_the_pod_does_not_load_is_named(tmp_path: Path) -> None:
    """The pod loads only acestep-v15-turbo (S1 2026-12-12, D-168): any other ACESTEP_DIT_MODEL,
    an old .env line for example, would label songs with a model that never ran."""
    common: dict[str, Any] = {"ram_gb": 4.0, "runpodctl": ("/x/runpodctl", "3.0.1")}
    old = preflight(
        settings(tmp_path, acestep_dit_model="acestep-v15-xl-turbo"),
        env(tmp_path),
        platform="win32",
        **common,
    )
    assert any("ACESTEP_DIT_MODEL=acestep-v15-xl-turbo" in w for w in old.warn)
    ok = preflight(settings(tmp_path), env(tmp_path), platform="win32", **common)
    assert any("ACESTEP_DIT_MODEL=acestep-v15-turbo" in o for o in ok.ok)
