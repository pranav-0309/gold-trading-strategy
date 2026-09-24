"""OpenRouter chat client with a single JSON operation (plan §7.1).

Only HTTP-touching module for LLM traffic. ``chat_json()`` POSTs
``/chat/completions`` with the model passed through opaquely, retries up to
twice on 429/5xx/timeout with backoff, and maps every failure to a typed error
(``LLMTimeout``, ``LLMProviderError``, or ``MalformedResponse``) — raw
``httpx``/``json`` exceptions never leak to agent nodes.
"""

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import httpx

from app.llm.config import AGENT_NAMES, AgentLLMConfig
from app.llm.parsing import MalformedResponse
from app.llm.tools import ToolCallRecord

if TYPE_CHECKING:
    from app.llm.tools import ToolExecutor  # noqa: F401 -- boundary doc; avoids runtime cycle

logger = logging.getLogger(__name__)

CHAT_COMPLETIONS_PATH = "/chat/completions"
MAX_RETRIES = 2
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class LLMError(Exception):
    """Base class for typed OpenRouter failures (safe for agent downgrade)."""

    def __init__(self, agent: str, code: str, message: str) -> None:
        super().__init__(f"LLM {code} for {agent}: {message}")
        self.agent = agent
        self.code = code


class LLMTimeout(LLMError):  # noqa: N818 -- parallels MalformedResponse naming
    """All attempts timed out."""

    def __init__(self, agent: str, message: str = "request timed out") -> None:
        super().__init__(agent, "timeout", message)


class LLMProviderError(LLMError):
    """Non-retryable HTTP status or exhausted retries."""

    def __init__(self, agent: str, message: str, status_code: int | None = None) -> None:
        super().__init__(agent, "provider-error", message)
        self.status_code = status_code


@dataclass(frozen=True)
class ChatResult:
    """Raw model body plus token usage and latency for cost rollup (plan §9)."""

    agent: str
    model: str
    raw: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    cost_usd_actual: float | None = None
    cost_source: Literal["gateway", "missing"] = "missing"
    # Gateway generation id. For tool-loop calls (``chat_with_tools``) this
    # is the LAST round's id — one step aggregates N rounds, and only the
    # final round's id is kept for audit correlation.
    generation_id: str | None = None

    def cost_usd(self, config: AgentLLMConfig) -> float:
        """Estimate this call's USD cost via the config pricing table.

        .. deprecated::
            Price-table estimate kept for backward compat. Prefer
            ``cost_usd_actual`` (Vercel AI Gateway actual cost) when present.
        """
        return config.cost_usd(self.model, self.prompt_tokens, self.completion_tokens)


@dataclass(frozen=True, slots=True)
class ChatResultWithCalls(ChatResult):
    """``ChatResult`` plus the executed tool-call audit trail (plan §5 A2)."""

    tool_calls: tuple[ToolCallRecord, ...] = ()


class OpenRouterClient:
    """Thin async wrapper over OpenRouter ``/chat/completions``."""

    def __init__(
        self,
        config: AgentLLMConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        backoff_base_s: float = 0.5,
        max_retries: int = MAX_RETRIES,
    ) -> None:
        self._config = config
        self._transport = transport
        self._backoff_base_s = backoff_base_s
        self._max_retries = max_retries

    def _api_key(self) -> str:
        return getattr(self._config, "ai_gateway_api_key", None) or self._config.openrouter_api_key or ""

    def _base_url(self) -> str:
        return getattr(self._config, "ai_gateway_base_url", None) or self._config.openrouter_base_url

    def _reasoning_effort(self, agent: str) -> str:
        try:
            return self._config.reasoning_for(agent)
        except AttributeError:
            return "high"

    async def chat_json(
        self, agent: str, system: str, user: str, *, model: str | None = None
    ) -> ChatResult:
        """Run one JSON chat completion for ``agent``.

        Raises ``LLMTimeout`` / ``LLMProviderError`` / ``MalformedResponse``.
        """
        if agent not in AGENT_NAMES:
            raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}")
        resolved_model = model or self._config.model_for(agent)
        effort = self._reasoning_effort(agent)
        payload = {
            "model": resolved_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self._config.temperature_for(agent),
            "response_format": {"type": "json_object"},
            "reasoning": {"effort": effort},
            "reasoning_effort": effort,
            "thinking": {"type": "enabled"},
        }
        headers = {"Authorization": f"Bearer {self._api_key()}"}
        if self._config.http_referer:
            headers["HTTP-Referer"] = self._config.http_referer
        if self._config.x_title:
            headers["X-Title"] = self._config.x_title
        url = self._base_url().rstrip("/") + CHAT_COMPLETIONS_PATH

        started = time.perf_counter()
        attempts = self._max_retries + 1
        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._config.openrouter_timeout_s
        ) as http:
            for attempt in range(1, attempts + 1):
                try:
                    response = await http.post(url, headers=headers, json=payload)
                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    logger.warning(
                        "llm.chat transport error",
                        extra={"agent": agent, "attempt": attempt, "error": str(exc)},
                    )
                    if attempt == attempts:
                        raise LLMTimeout(agent, f"attempt {attempt}: {exc}") from exc
                    await asyncio.sleep(self._backoff_base_s * (2 ** (attempt - 1)))
                    continue
                if response.status_code in RETRYABLE_STATUS:
                    logger.warning(
                        "llm.chat retryable status",
                        extra={
                            "agent": agent,
                            "attempt": attempt,
                            "status": response.status_code,
                        },
                    )
                    if attempt == attempts:
                        raise LLMProviderError(
                            agent,
                            f"status {response.status_code} after {attempts} attempts",
                            response.status_code,
                        )
                    await asyncio.sleep(self._backoff_base_s * (2 ** (attempt - 1)))
                    continue
                if response.status_code >= 400:
                    raise LLMProviderError(
                        agent,
                        f"status {response.status_code}: {response.text[:200]}",
                        response.status_code,
                    )
                latency_ms = (time.perf_counter() - started) * 1000.0
                return self._result_from_response(agent, resolved_model, response, latency_ms)
        raise AssertionError("unreachable")  # pragma: no cover

    async def chat_with_tools(
        self,
        agent: str,
        system: str,
        user: str,
        *,
        tools: list[dict],
        execute: Callable[[str, dict[str, Any]], Awaitable[str]],
        max_iters: int = 4,
        model: str | None = None,
        timeout_s: float | None = 120.0,
    ) -> ChatResultWithCalls:
        """Run an agentic tool loop for ``agent`` (plan §5 A2).

        POSTs ``tools=`` + ``tool_choice="auto"`` (no ``response_format`` —
        OpenRouter rejects tools+strict-json combos on some models). When the
        model returns ``tool_calls``, each call is executed via ``execute``
        (exceptions become ``"error: executor-<Type>"`` strings), the
        assistant + tool messages are appended, and the loop re-POSTs. When
        no ``tool_calls`` come back, the content is the final JSON string.

        Total loop budget ``timeout_s`` seconds (default 120s, inside the
        300s graph budget; ``None`` disables the budget). Each round's POST
        is clamped to ``min(remaining, openrouter_timeout_s)``; exceeding
        the budget before/after a round raises ``LLMTimeout``.

        Cost/id rollup: per-round gateway costs are summed into
        ``cost_usd_actual`` (``None`` when no round reported one); the
        returned ``generation_id`` is the LAST round's response id, since
        one tool-loop step spans N rounds but the audit log stores one id
        per step (see ``LlmUsageDoc.generationId``).

        Raises ``LLMTimeout`` / ``LLMProviderError`` / ``MalformedResponse``.
        """
        if agent not in AGENT_NAMES:
            raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}")
        resolved_model = model or self._config.model_for(agent)
        effort = self._reasoning_effort(agent)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        headers = {"Authorization": f"Bearer {self._api_key()}"}
        if self._config.http_referer:
            headers["HTTP-Referer"] = self._config.http_referer
        if self._config.x_title:
            headers["X-Title"] = self._config.x_title
        url = self._base_url().rstrip("/") + CHAT_COMPLETIONS_PATH

        records: list[ToolCallRecord] = []
        total_prompt = 0
        total_completion = 0
        total_cost_actual: float = 0.0
        has_cost_actual = False
        last_generation_id: str | None = None
        last_text = ""
        started = time.perf_counter()
        deadline = time.monotonic() + timeout_s if timeout_s is not None else None
        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._config.openrouter_timeout_s
        ) as http:
            for iteration in range(max_iters):
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise LLMTimeout(agent, "tool loop budget exceeded")
                    request_timeout = min(remaining, self._config.openrouter_timeout_s)
                else:
                    request_timeout = self._config.openrouter_timeout_s
                # Reserve the last round for a forced answer: the model gets
                # ``max_iters - 1`` tool rounds, then one completion with the
                # ``tools`` key REMOVED so it must emit its JSON instead of
                # calling tools until the budget runs out (the "tool loop
                # exhausted" failure). Omitting ``tools`` is the only reliable
                # force: some gateway models (e.g. deepseek-v4.1-flash) ignore
                # ``tool_choice="none"`` and keep returning tool calls.
                # ``max_iters <= 1`` keeps the legacy single tool-enabled round.
                is_final = max_iters > 1 and iteration == max_iters - 1
                payload: dict[str, Any] = {
                    "model": resolved_model,
                    "messages": messages,
                    "temperature": self._config.temperature_for(agent),
                    "reasoning": {"effort": effort},
                    "reasoning_effort": effort,
                    "thinking": {"type": "enabled"},
                }
                if not is_final:
                    payload["tools"] = tools
                    payload["tool_choice"] = "auto"
                response = await self._post_with_retry(
                    http, url, headers, payload, agent, timeout=request_timeout
                )
                last_text = response.text
                try:
                    body: Any = response.json()
                except ValueError as exc:
                    raise MalformedResponse(
                        agent, f"response is not JSON: {exc}", response.text
                    ) from exc
                content, raw_calls = _dig_message(body)
                usage = body.get("usage", {}) if isinstance(body, dict) else {}
                prompt_tokens = usage.get("prompt_tokens", 0) if isinstance(usage, dict) else 0
                completion_tokens = (
                    usage.get("completion_tokens", 0) if isinstance(usage, dict) else 0
                )
                try:
                    total_prompt += int(prompt_tokens)
                    total_completion += int(completion_tokens)
                except (TypeError, ValueError) as exc:
                    raise MalformedResponse(
                        agent, f"non-integer usage: {usage!r}", response.text
                    ) from exc
                round_cost = _extract_gateway_cost(body)
                if round_cost is not None:
                    total_cost_actual += round_cost
                    has_cost_actual = True
                round_generation_id = _extract_generation_id(body)
                if round_generation_id is not None:
                    last_generation_id = round_generation_id
                if not raw_calls:
                    if not isinstance(content, str) or not content:
                        raise MalformedResponse(
                            agent, "missing final content", response.text
                        )
                    if deadline is not None and time.monotonic() >= deadline:
                        raise LLMTimeout(agent, "tool loop budget exceeded")
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    return ChatResultWithCalls(
                        agent=agent,
                        model=resolved_model,
                        raw=content,
                        prompt_tokens=total_prompt,
                        completion_tokens=total_completion,
                        latency_ms=latency_ms,
                        cost_usd_actual=total_cost_actual if has_cost_actual else None,
                        cost_source="gateway" if has_cost_actual else "missing",
                        generation_id=last_generation_id,
                        tool_calls=tuple(records),
                    )
                executed: list[tuple[str, str, str, str]] = []
                for index, call in enumerate(raw_calls):
                    fn = call.get("function", {}) if isinstance(call, dict) else {}
                    if not isinstance(fn, dict):
                        fn = {}
                    name = fn.get("name", "")
                    if not isinstance(name, str):
                        name = ""
                    raw_args = fn.get("arguments", "{}")
                    if isinstance(raw_args, dict):
                        args = raw_args
                        args_str = json.dumps(raw_args)
                    elif isinstance(raw_args, str):
                        args_str = raw_args
                        try:
                            args = json.loads(raw_args) if raw_args.strip() else {}
                        except ValueError:
                            args = {}
                        if not isinstance(args, dict):
                            args = {}
                    else:
                        args = {}
                        args_str = "{}"
                    call_id = (
                        call.get("id") if isinstance(call, dict) else None
                    ) or f"call_{len(records) + index}"
                    if not isinstance(call_id, str):
                        call_id = f"call_{len(records) + index}"
                    call_started = time.perf_counter()
                    try:
                        result = await execute(name, args)
                    except Exception as exc:  # noqa: BLE001 -- executor fault in-loop
                        result = f"error: executor-{type(exc).__name__}"
                    if not isinstance(result, str):
                        result = str(result)
                    call_latency_ms = (time.perf_counter() - call_started) * 1000.0
                    records.append(
                        ToolCallRecord(
                            name=name,
                            args=args,
                            result_preview=result[:2000],
                            latency_ms=call_latency_ms,
                        )
                    )
                    executed.append((call_id, name, args_str, result))
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": args_str},
                        }
                        for call_id, name, args_str, _ in executed
                    ],
                }
                messages.append(assistant_msg)
                for call_id, _, _, result in executed:
                    messages.append(
                        {"role": "tool", "tool_call_id": call_id, "content": result}
                    )
                if deadline is not None and time.monotonic() >= deadline:
                    raise LLMTimeout(agent, "tool loop budget exceeded")
        raise MalformedResponse(agent, "tool loop exhausted", last_text)

    async def _post_with_retry(
        self,
        http: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        agent: str,
        timeout: float | None = None,
    ) -> httpx.Response:
        """POST one chat payload with the same retry policy as ``chat_json``."""
        attempts = self._max_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                kwargs: dict[str, Any] = {"headers": headers, "json": payload}
                if timeout is not None:
                    kwargs["timeout"] = timeout
                response = await http.post(url, **kwargs)
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                logger.warning(
                    "llm.chat transport error",
                    extra={"agent": agent, "attempt": attempt, "error": str(exc)},
                )
                if attempt == attempts:
                    raise LLMTimeout(agent, f"attempt {attempt}: {exc}") from exc
                await asyncio.sleep(self._backoff_base_s * (2 ** (attempt - 1)))
                continue
            if response.status_code in RETRYABLE_STATUS:
                logger.warning(
                    "llm.chat retryable status",
                    extra={
                        "agent": agent,
                        "attempt": attempt,
                        "status": response.status_code,
                    },
                )
                if attempt == attempts:
                    raise LLMProviderError(
                        agent,
                        f"status {response.status_code} after {attempts} attempts",
                        response.status_code,
                    )
                await asyncio.sleep(self._backoff_base_s * (2 ** (attempt - 1)))
                continue
            if response.status_code >= 400:
                raise LLMProviderError(
                    agent,
                    f"status {response.status_code}: {response.text[:200]}",
                    response.status_code,
                )
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _result_from_response(
        agent: str, model: str, response: httpx.Response, latency_ms: float
    ) -> ChatResult:
        try:
            body: Any = response.json()
        except ValueError as exc:
            raise MalformedResponse(agent, f"response is not JSON: {exc}", response.text) from exc
        content = _dig_content(body)
        if content is None:
            raise MalformedResponse(agent, "missing choices[0].message.content", response.text)
        usage = body.get("usage", {}) if isinstance(body, dict) else {}
        prompt_tokens = usage.get("prompt_tokens", 0) if isinstance(usage, dict) else 0
        completion_tokens = usage.get("completion_tokens", 0) if isinstance(usage, dict) else 0
        try:
            prompt_tokens = int(prompt_tokens)
            completion_tokens = int(completion_tokens)
        except (TypeError, ValueError) as exc:
            raise MalformedResponse(agent, f"non-integer usage: {usage!r}", response.text) from exc
        cost_usd_actual = _extract_gateway_cost(body)
        return ChatResult(
            agent=agent,
            model=model,
            raw=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            cost_usd_actual=cost_usd_actual,
            cost_source="gateway" if cost_usd_actual is not None else "missing",
            generation_id=_extract_generation_id(body),
        )


def _extract_generation_id(body: Any) -> str | None:
    """Return ``body["id"]`` when it is a non-empty string, else ``None``."""
    if not isinstance(body, dict):
        return None
    value = body.get("id")
    if isinstance(value, str) and value:
        return value
    return None


def _extract_gateway_cost(body: Any) -> float | None:
    """Return the Vercel AI Gateway actual cost, or ``None`` when absent.

    Looks (in order) at ``providerMetadata.gateway.cost`` (AI SDK shape),
    ``gateway.cost``, top-level ``cost``, and ``usage.cost`` (some gateway
    responses nest the charge under ``usage``). Non-finite values (NaN/inf)
    are rejected. Never raises: missing keys or non-numeric values yield
    ``None`` plus a redacted debug log (key names only, never the body).
    """
    if not isinstance(body, dict):
        return None
    candidates: list[Any] = []
    provider_metadata = body.get("providerMetadata")
    if isinstance(provider_metadata, dict):
        gateway = provider_metadata.get("gateway")
        if isinstance(gateway, dict):
            candidates.append(gateway.get("cost"))
    gateway_top = body.get("gateway")
    if isinstance(gateway_top, dict):
        candidates.append(gateway_top.get("cost"))
    candidates.append(body.get("cost"))
    usage = body.get("usage")
    if isinstance(usage, dict):
        candidates.append(usage.get("cost"))
    for raw in candidates:
        if raw is None or isinstance(raw, bool):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        return value
    logger.debug(
        "llm.gateway cost absent",
        extra={"top_keys": sorted(str(key) for key in body)},
    )
    return None


def _dig_content(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    return content if isinstance(content, str) else None


def _dig_message(body: Any) -> tuple[str | None, list[dict[str, Any]] | None]:
    """Return ``(content, tool_calls)`` from an OpenAI-style response body."""
    if not isinstance(body, dict):
        return (None, None)
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return (None, None)
    first = choices[0]
    if not isinstance(first, dict):
        return (None, None)
    message = first.get("message")
    if not isinstance(message, dict):
        return (None, None)
    content = message.get("content")
    tool_calls = message.get("tool_calls")
    return (
        content if isinstance(content, str) else None,
        tool_calls
        if isinstance(tool_calls, list)
        and all(isinstance(call, dict) for call in tool_calls)
        else None,
    )


__all__ = [
    "CHAT_COMPLETIONS_PATH",
    "MAX_RETRIES",
    "ChatResult",
    "ChatResultWithCalls",
    "LLMError",
    "LLMProviderError",
    "LLMTimeout",
    "OpenRouterClient",
]
