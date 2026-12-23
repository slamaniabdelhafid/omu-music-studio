"""LLM provider: structured (schema-validated) completions for the reasoning agents.

The real provider talks to any Anthropic-compatible Messages endpoint: DeepSeek's for v1
(ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic), Anthropic's own when the override is
unset. Structured output is a forced tool call whose input schema is the agent's pydantic
schema, validated here. A reply that fails validation, or breaks a rule the caller's `check`
reports, gets one correction turn (D-051, D-052).
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import anthropic
from pydantic import BaseModel, ValidationError

from omu.observability import get_logger
from omu.providers.pricing import llm_cost_usd


@dataclass(frozen=True)
class LLMUsage:
    provider: str
    model: str
    input_tokens: int  # includes cached_input_tokens
    output_tokens: int
    cached_input_tokens: int = 0  # part of input_tokens served from the provider's cache
    cost_usd: float | None = None  # None when the model has no known price


@dataclass(frozen=True)
class LLMResult[T: BaseModel]:
    value: T
    usage: LLMUsage
    # Problems `check` still reported after the correction turn; the caller falls back in code.
    unresolved: list[str] = field(default_factory=list)


# A semantic check on a schema-valid reply: returns the problems to correct (empty = fine).
Check = Callable[[Any], list[str]]


class LLMProvider(Protocol):
    async def structured[T: BaseModel](
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        task: str,
        check: Check | None = None,
    ) -> LLMResult[T]:
        """Return an instance of `schema`. `task` names the calling agent (for logs/costs).
        If `check` reports problems, the provider may ask the model once to correct them;
        whatever is still wrong comes back in `unresolved`."""
        ...


MockResponder = Callable[[str], BaseModel]


class MockLLM:
    """Deterministic LLM for development and tests.

    Responses come from per-schema responder functions (see omu.pipeline.mock_responses),
    keyed by the requested schema class, so agents exercise their real prompt-building and
    parsing paths without a network call.
    """

    def __init__(self, responders: dict[type[BaseModel], MockResponder]) -> None:
        self._responders = responders
        self.calls: list[tuple[str, str]] = []  # (task, prompt) — inspected by tests

    async def structured[T: BaseModel](
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        task: str,
        check: Check | None = None,
    ) -> LLMResult[T]:
        self.calls.append((task, prompt))
        try:
            responder = self._responders[schema]
        except KeyError:
            raise LookupError(f"MockLLM has no responder for {schema.__name__}") from None
        value = schema.model_validate(responder(prompt).model_dump())
        tokens_in = len(system.split()) + len(prompt.split())
        usage = LLMUsage("mock", "mock-llm", tokens_in, len(value.model_dump_json().split()))
        # Canned replies can't be corrected, so problems go straight back to the caller.
        return LLMResult(value=value, usage=usage, unresolved=check(value) if check else [])


class LLMError(RuntimeError):
    """An LLM call that failed in a way the stage should report, with a plain message."""


def inline_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """The schema's JSON schema with every `$ref` expanded in place. Tool input schemas are
    safest self-contained: not every Anthropic-compatible endpoint resolves `$defs`."""
    raw = schema.model_json_schema()
    defs = raw.pop("$defs", {})

    def expand(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = copy.deepcopy(defs[ref.removeprefix("#/$defs/")])
                extra = {k: v for k, v in node.items() if k != "$ref"}
                return expand({**target, **extra})
            return {k: expand(v) for k, v in node.items()}
        if isinstance(node, list):
            return [expand(v) for v in node]
        return node

    expanded: dict[str, Any] = expand(raw)
    return expanded


class AnthropicCompatibleLLM:
    """Structured completions over the Anthropic Messages API (DeepSeek for v1).

    Transient failures (429, 5xx, timeouts, dropped connections) are retried by the SDK
    (`max_retries`). A reply without the tool call, or one that fails validation, gets one
    more turn here: DeepSeek documents occasional empty replies. Errors the owner can fix (bad
    key, no balance, unknown model) fail at once with a message that says so.
    """

    PROVIDER = "anthropic_compatible"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout_s: float = 60.0,
        max_retries: int = 2,
        max_tokens: int = 8192,
        temperature: float | None = 0.7,  # DeepSeek: 0-2; None leaves the provider default
        http_client: Any = None,  # an httpx2.AsyncClient (the SDK's HTTP library); tests inject one
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.model = model
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._clock = clock
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_s,
            max_retries=max_retries,
            http_client=http_client,
        )
        self._log = get_logger("omu.llm")

    async def structured[T: BaseModel](
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        task: str,
        check: Check | None = None,
    ) -> LLMResult[T]:
        tool_name = f"submit_{schema.__name__.lower()}"
        tool = {
            "name": tool_name,
            "description": f"Submit the {schema.__name__} for this request.",
            "input_schema": inline_schema(schema),
        }
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        spent = [0, 0, 0]  # input, output, cached input, summed over attempts (all are billed)
        problem = ""
        for attempt in range(2):
            response = await self._call(system, messages, tool, task)
            cached = getattr(response.usage, "cache_read_input_tokens", None) or 0
            spent[0] += response.usage.input_tokens + cached
            spent[1] += response.usage.output_tokens
            spent[2] += cached
            call = next(
                (b for b in response.content if b.type == "tool_use" and b.name == tool_name),
                None,
            )
            if call is None:
                problem = "the reply had no structured output"
                self._log.warning("llm.no_tool_call", task=task, attempt=attempt)
                continue
            try:
                value = schema.model_validate(call.input)
            except ValidationError as exc:
                problem = f"the reply failed validation ({exc.error_count()} errors)"
                self._log.warning(
                    "llm.invalid_output",
                    task=task,
                    attempt=attempt,
                    errors=exc.error_count(),
                    # Field paths and error types only: never the values, which carry user text.
                    where=[f"{'.'.join(map(str, e['loc']))}:{e['type']}" for e in exc.errors()][:8],
                )
                messages += _correction(response, call.id, "Invalid input", _errors(exc))
                continue
            problems = check(value) if check else []
            if problems and attempt == 0:
                self._log.info("llm.correction_turn", task=task, problems=len(problems))
                messages += _correction(response, call.id, "Rule violations", _bullets(problems))
                continue
            return LLMResult(value=value, usage=self._usage(*spent), unresolved=problems)
        raise LLMError(f"{task}: {problem}, also after a retry")

    async def _call(
        self, system: str, messages: list[dict[str, Any]], tool: dict[str, Any], task: str
    ) -> Any:
        try:
            return await self._client.messages.create(  # type: ignore[call-overload]
                model=self.model,
                max_tokens=self._max_tokens,
                system=system,
                messages=messages,
                tools=[tool],
                tool_choice={"type": "tool", "name": tool["name"]},
                # DeepSeek's thinking mode is on by default and rejects a forced tool choice
                # ("Thinking mode does not support this tool_choice", seen 2026-10-18).
                thinking={"type": "disabled"},
                # This SDK version dropped `temperature` from its signature; DeepSeek's
                # Anthropic API still documents it, so it goes in the body.
                extra_body=None
                if self._temperature is None
                else {"temperature": self._temperature},
            )
        except anthropic.AuthenticationError:
            raise LLMError("the LLM provider rejected the API key (401)") from None
        except anthropic.PermissionDeniedError:
            raise LLMError("the LLM provider refused the request (403)") from None
        except anthropic.APIStatusError as exc:
            if exc.status_code == 402:
                raise LLMError("the LLM account has no balance left (402)") from None
            if exc.status_code == 400:
                raise LLMError(
                    f"the LLM provider rejected the request (400): {_detail(exc)}"
                ) from None
            raise LLMError(
                f"{task}: the LLM provider failed ({exc.status_code}) after retries"
            ) from None
        except anthropic.APITimeoutError:
            raise LLMError(f"{task}: the LLM call timed out after retries") from None
        except anthropic.APIConnectionError:
            raise LLMError(f"{task}: could not reach the LLM provider after retries") from None

    def _usage(self, input_tokens: int, output_tokens: int, cached: int) -> LLMUsage:
        at = self._clock() if self._clock else None
        cost = llm_cost_usd(self.model, input_tokens - cached, cached, output_tokens, at)
        return LLMUsage(self.PROVIDER, self.model, input_tokens, output_tokens, cached, cost)


def _correction(response: Any, tool_use_id: str, what: str, details: str) -> list[dict[str, Any]]:
    """The two messages of a correction turn: the model's own reply, then an error result for
    its tool call listing what to fix."""
    return [
        {"role": "assistant", "content": [b.model_dump() for b in response.content]},
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "is_error": True,
                    "content": f"{what}. Fix these and call the tool again:\n{details}",
                }
            ],
        },
    ]


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _errors(exc: ValidationError) -> str:
    return "\n".join(
        f"- {'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors()
    )


def _detail(exc: anthropic.APIStatusError) -> str:
    body = exc.body
    if isinstance(body, dict):
        err = body.get("error")
        message = err.get("message") if isinstance(err, dict) else None
        if isinstance(message, str):
            return message[:200]
    return "no detail"
