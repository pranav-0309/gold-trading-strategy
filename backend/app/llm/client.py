"""OpenRouter chat client with a single JSON operation (plan §7.1).

Only HTTP-touching module for LLM traffic. ``chat_json()`` POSTs
``/chat/completions`` with the model passed through opaquely, retries up to
twice on 429/5xx/timeout with backoff, and maps every failure to a typed error
(``LLMTimeout``, ``LLMProviderError``, or ``MalformedResponse``) — raw
``httpx``/``json`` exceptions never leak to agent nodes.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.llm.config import AGENT_NAMES, AgentLLMConfig
from app.llm.parsing import MalformedResponse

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

    def cost_usd(self, config: AgentLLMConfig) -> float:
        """Estimate this call's USD cost via the config pricing table."""
        return config.cost_usd(self.model, self.prompt_tokens, self.completion_tokens)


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

    async def chat_json(
        self, agent: str, system: str, user: str, *, model: str | None = None
    ) -> ChatResult:
        """Run one JSON chat completion for ``agent``.

        Raises ``LLMTimeout`` / ``LLMProviderError`` / ``MalformedResponse``.
        """
        if agent not in AGENT_NAMES:
            raise ValueError(f"Unknown agent {agent!r}; expected one of {AGENT_NAMES}")
        resolved_model = model or self._config.model_for(agent)
        payload = {
            "model": resolved_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self._config.temperature_for(agent),
            "response_format": {"type": "json_object"},
        }
        headers = {"Authorization": f"Bearer {self._config.openrouter_api_key or ''}"}
        if self._config.http_referer:
            headers["HTTP-Referer"] = self._config.http_referer
        if self._config.x_title:
            headers["X-Title"] = self._config.x_title
        url = self._config.openrouter_base_url.rstrip("/") + CHAT_COMPLETIONS_PATH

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
        return ChatResult(
            agent=agent,
            model=model,
            raw=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
        )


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


__all__ = [
    "CHAT_COMPLETIONS_PATH",
    "MAX_RETRIES",
    "ChatResult",
    "LLMError",
    "LLMProviderError",
    "LLMTimeout",
    "OpenRouterClient",
]
