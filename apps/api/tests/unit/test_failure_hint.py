"""A failed run says what to do when the cause is known (UX review, 2026-12-10)."""

from omu.db.models.enums import Stage
from omu.pipeline.nodes._common import StageFailed
from omu.providers.gpu import GpuJobFailed, GpuUnavailable
from omu.providers.llm import LLMError
from omu.worker.jobs import failure_hint


def wrapped(cause: BaseException) -> StageFailed:
    try:
        try:
            raise cause
        except BaseException as exc:
            raise StageFailed(Stage.GENERATION, exc) from exc
    except StageFailed as outer:
        return outer


def test_a_stopped_pod_says_to_start_a_session() -> None:
    hint = failure_hint(wrapped(GpuUnavailable("The GPU service isn't reachable. /srv/x")))
    assert hint and "start a GPU session" in hint and "/srv" not in hint


def test_a_refused_key_says_which_key() -> None:
    hint = failure_hint(wrapped(GpuJobFailed("the GPU service rejected the API key (ACE)")))
    assert hint and "ACE_STEP_API_KEY" in hint
    assert "LLM" in (failure_hint(wrapped(LLMError("rejected the API key (401)"))) or "")


def test_a_timeout_and_an_unknown_failure() -> None:
    assert "too long" in (failure_hint(wrapped(TimeoutError())) or "")
    assert failure_hint(wrapped(ValueError("boom"))) is None
    assert failure_hint(wrapped(GpuJobFailed("GPU music job failed: x"))) is None


def test_an_llm_timeout_is_not_called_a_gpu_timeout() -> None:
    """Review finding: LLMError(...) from None keeps the HTTP TimeoutError as its __context__."""
    try:
        try:
            raise TimeoutError
        except TimeoutError:
            raise LLMError("the LLM call timed out after retries") from None
    except LLMError as exc:
        assert failure_hint(wrapped(exc)) is None
