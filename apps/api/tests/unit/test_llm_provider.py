"""The Anthropic-compatible LLM provider (DeepSeek for v1), against a fake HTTP transport."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx2 as httpx  # the anthropic SDK is built on httpx2
import pytest
from pydantic import BaseModel, Field

from omu.pipeline.schemas import Blueprint
from omu.providers.llm import AnthropicCompatibleLLM, LLMError, inline_schema
from omu.providers.pricing import is_deepseek_peak, llm_cost_usd

BASE_URL = "https://llm.test/anthropic"
OFF_PEAK = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)  # a Saturday
PEAK = datetime(2026, 10, 19, 7, 30, tzinfo=UTC)  # a Monday, 07:30 UTC


class Pick(BaseModel):
    word: str
    score: int = Field(ge=0, le=10)


Reply = Callable[[dict[str, Any]], httpx.Response]


def message(content: list[dict[str, Any]], *, inp: int = 100, out: int = 20, cached: int = 0):
    return httpx.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "deepseek-flash",
            "content": content,
            "stop_reason": "tool_use",
            "usage": {
                "input_tokens": inp,
                "output_tokens": out,
                "cache_read_input_tokens": cached,
            },
        },
    )


def tool_use(payload: dict[str, Any], name: str = "submit_pick") -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_1", "name": name, "input": payload}


def make_llm(replies: list[Reply], *, model: str = "deepseek-flash", when: datetime = OFF_PEAK):
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append({"body": body, "headers": dict(request.headers), "url": str(request.url)})
        return replies[min(len(requests), len(replies)) - 1](body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = AnthropicCompatibleLLM(
        api_key="test-key-not-real",
        base_url=BASE_URL,
        model=model,
        max_retries=1,
        http_client=client,
        clock=lambda: when,
    )
    return llm, requests


async def test_structured_output_is_a_forced_tool_call_and_counts_tokens() -> None:
    llm, requests = make_llm([lambda _: message([tool_use({"word": "dusk", "score": 7})])])
    result = await llm.structured(system="sys", prompt="pick one", schema=Pick, task="t")

    assert result.value == Pick(word="dusk", score=7)
    body = requests[0]["body"]
    assert requests[0]["url"] == f"{BASE_URL}/v1/messages"
    assert body["model"] == "deepseek-flash"
    assert body["system"] == "sys"
    assert body["temperature"] == 0.7
    assert body["thinking"] == {"type": "disabled"}  # DeepSeek rejects forced tools otherwise
    assert body["tool_choice"] == {"type": "tool", "name": "submit_pick"}
    assert body["tools"][0]["input_schema"]["properties"]["score"]["maximum"] == 10
    assert result.usage.input_tokens == 100
    assert result.usage.output_tokens == 20
    # Off-peak flash: (100 * 0.30 + 20 * 1.20) / 2 per 1M tokens.
    assert result.usage.cost_usd == pytest.approx(27e-6)


async def test_cached_input_is_priced_as_a_cache_hit() -> None:
    llm, _ = make_llm(
        [lambda _: message([tool_use({"word": "a", "score": 1})], inp=40, out=10, cached=60)],
        when=PEAK,
    )
    result = await llm.structured(system="s", prompt="p", schema=Pick, task="t")
    assert result.usage.input_tokens == 100
    assert result.usage.cached_input_tokens == 60
    assert result.usage.cost_usd == pytest.approx((40 * 0.30 + 60 * 0.006 + 10 * 1.20) / 1e6)


async def test_invalid_output_gets_one_repair_turn_with_the_errors() -> None:
    llm, requests = make_llm(
        [
            lambda _: message([tool_use({"word": "x", "score": 99})]),
            lambda _: message([tool_use({"word": "x", "score": 9})]),
        ]
    )
    result = await llm.structured(system="s", prompt="p", schema=Pick, task="t")

    assert result.value.score == 9
    repair = requests[1]["body"]["messages"]
    assert [m["role"] for m in repair] == ["user", "assistant", "user"]
    feedback = repair[2]["content"][0]
    assert feedback["type"] == "tool_result" and feedback["is_error"] is True
    assert "score" in feedback["content"]
    assert result.usage.input_tokens == 200  # both attempts are billed and counted


async def test_an_empty_reply_is_retried_once_then_fails_plainly() -> None:
    llm, requests = make_llm([lambda _: message([])])
    with pytest.raises(LLMError, match="no structured output, also after a retry"):
        await llm.structured(system="s", prompt="p", schema=Pick, task="direction")
    assert len(requests) == 2


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "rejected the API key"),
        (402, "no balance left"),
        (400, "rejected the request \\(400\\): Model Not Exist"),
    ],
)
async def test_errors_the_owner_can_fix_fail_at_once(status: int, expected: str) -> None:
    error = {
        "type": "error",
        "error": {"type": "invalid_request_error", "message": "Model Not Exist"},
    }
    llm, requests = make_llm([lambda _: httpx.Response(status, json=error)])
    with pytest.raises(LLMError, match=expected):
        await llm.structured(system="s", prompt="p", schema=Pick, task="t")
    assert len(requests) == 1  # not retried


async def test_server_errors_are_retried_then_reported() -> None:
    llm, requests = make_llm([lambda _: httpx.Response(503, json={"error": {"message": "busy"}})])
    with pytest.raises(LLMError, match="failed \\(503\\) after retries"):
        await llm.structured(system="s", prompt="p", schema=Pick, task="t")
    assert len(requests) == 2  # the first try plus max_retries=1


async def test_a_transient_failure_then_success_returns_the_value() -> None:
    llm, _ = make_llm(
        [
            lambda _: httpx.Response(529, json={"error": {"message": "overloaded"}}),
            lambda _: message([tool_use({"word": "ok", "score": 5})]),
        ]
    )
    result = await llm.structured(system="s", prompt="p", schema=Pick, task="t")
    assert result.value.word == "ok"


def test_the_key_is_sent_only_in_its_header() -> None:
    llm, requests = make_llm([lambda _: message([tool_use({"word": "a", "score": 1})])])
    import asyncio

    asyncio.run(llm.structured(system="s", prompt="p", schema=Pick, task="t"))
    assert requests[0]["headers"]["x-api-key"] == "test-key-not-real"
    assert "test-key-not-real" not in json.dumps(requests[0]["body"])


def test_inline_schema_expands_nested_models() -> None:
    schema = inline_schema(Blueprint)
    assert "$defs" not in json.dumps(schema)
    assert "$ref" not in json.dumps(schema)
    section = schema["properties"]["sections"]["items"]
    assert "duration_s" in section["properties"]


def test_deepseek_peak_windows() -> None:
    assert is_deepseek_peak(PEAK)
    assert not is_deepseek_peak(OFF_PEAK)
    assert not is_deepseek_peak(datetime(2026, 10, 19, 4, 0, tzinfo=UTC))  # 04:00 is off-peak
    assert is_deepseek_peak(datetime(2026, 10, 19, 9, 59, tzinfo=UTC))
    assert not is_deepseek_peak(datetime(2026, 10, 19, 10, 0, tzinfo=UTC))


def test_unknown_models_have_no_price() -> None:
    assert llm_cost_usd("mock-llm", 10, 0, 10, PEAK) is None
    assert llm_cost_usd("deepseek-v4-pro", 1_000_000, 0, 0, PEAK) == pytest.approx(1.32)


def test_stage_cost_sums_priced_calls_only() -> None:
    from decimal import Decimal

    from omu.pipeline.db_store import _cost
    from omu.providers.llm import LLMUsage

    priced = LLMUsage("p", "deepseek-flash", 10, 10, 0, 0.00001)
    unpriced = LLMUsage("mock", "mock-llm", 10, 10)
    assert _cost([priced, priced, unpriced]) == Decimal("0.00002")
    assert _cost([unpriced]) is None
    assert _cost([]) is None


async def test_a_failed_check_gets_one_correction_turn() -> None:
    llm, requests = make_llm(
        [
            lambda _: message([tool_use({"word": "bad", "score": 1})]),
            lambda _: message([tool_use({"word": "good", "score": 1})]),
        ]
    )

    def check(p: Pick) -> list[str]:
        return [] if p.word == "good" else ['word must be "good"']

    result = await llm.structured(system="s", prompt="p", schema=Pick, task="t", check=check)
    assert result.value.word == "good" and result.unresolved == []
    feedback = requests[1]["body"]["messages"][2]["content"][0]
    assert feedback["is_error"] is True and 'word must be "good"' in feedback["content"]


async def test_problems_left_after_the_correction_turn_are_returned_not_raised() -> None:
    llm, requests = make_llm([lambda _: message([tool_use({"word": "bad", "score": 1})])])
    result = await llm.structured(
        system="s", prompt="p", schema=Pick, task="t", check=lambda p: ["still bad"]
    )
    assert result.value.word == "bad"
    assert result.unresolved == ["still bad"]
    assert len(requests) == 2  # one correction turn, no more
