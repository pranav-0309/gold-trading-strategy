"""OpenRouter client tests over httpx mock transport (plan §12 LLM-client row).

Zero network: every test injects an ``httpx.MockTransport``. Local fixtures
only — no conftest changes (conftest.py is read-only for this wave).
"""

import json
from collections.abc import Callable

import httpx
import pytest

from app.llm.client import LLMProviderError, LLMTimeout, OpenRouterClient
from app.llm.config import AgentLLMConfig
from app.llm.fake import FakeLLM
from app.llm.parsing import MalformedResponse, parse_macro, parse_technical

Handler = Callable[[httpx.Request], httpx.Response]

_BODY = json.dumps({"direction": "long", "confidence": 0.8, "rationale": "Mocked."})


def _ok_payload() -> dict[str, object]:
    return {
        "choices": [{"message": {"content": _BODY}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 25},
    }


def _make_client(handler: Handler) -> OpenRouterClient:
    config = AgentLLMConfig(openrouter_api_key="test-key")
    return OpenRouterClient(config, transport=httpx.MockTransport(handler), backoff_base_s=0.0)


async def test_auth_header_and_body_shape() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["url"] = str(request.url)
        payload = json.loads(request.content.decode())
        seen["model"] = payload["model"]
        seen["response_format"] = payload["response_format"]["type"]
        seen["reasoning"] = payload["reasoning"]["effort"]
        seen["reasoning_effort"] = payload["reasoning_effort"]
        seen["thinking"] = payload["thinking"]["type"]
        return httpx.Response(200, json=_ok_payload())

    client = _make_client(handler)
    result = await client.chat_json("technical", "sys", "user")
    assert seen["auth"] == "Bearer test-key"
    assert seen["url"].endswith("/chat/completions")
    assert seen["model"] == AgentLLMConfig(openrouter_api_key="test-key").model_for("technical")
    assert seen["response_format"] == "json_object"
    assert seen["reasoning"] == "high"
    assert seen["reasoning_effort"] == "high"
    assert seen["thinking"] == "enabled"
    assert result.raw == _BODY


async def test_reasoning_effort_custom_low_for_macro() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        seen["reasoning"] = payload["reasoning"]
        seen["reasoning_effort"] = payload["reasoning_effort"]
        seen["thinking"] = payload["thinking"]
        return httpx.Response(200, json=_ok_payload())

    try:
        config = AgentLLMConfig(openrouter_api_key="test-key", reasoning_effort_macro="low")  # type: ignore[call-arg]
    except TypeError:
        # Config agent hasn't landed reasoning fields yet: stub reasoning_for.
        config = AgentLLMConfig(openrouter_api_key="test-key")
        object.__setattr__(
            config, "reasoning_for", lambda agent: "low" if agent == "macro" else "high"
        )
    client = OpenRouterClient(config, transport=httpx.MockTransport(handler), backoff_base_s=0.0)
    await client.chat_json("macro", "sys", "user")
    assert seen["reasoning"] == {"effort": "low"}
    assert seen["reasoning_effort"] == "low"
    assert seen["thinking"] == {"type": "enabled"}


async def test_usage_passthrough_and_latency() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_payload())

    result = await _make_client(handler).chat_json("macro", "sys", "user")
    assert (result.prompt_tokens, result.completion_tokens) == (100, 25)
    assert result.latency_ms >= 0.0
    assert result.cost_usd(AgentLLMConfig()) > 0.0


async def test_retry_429_then_success() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(200, json=_ok_payload())

    result = await _make_client(handler).chat_json("forecast", "sys", "user")
    assert len(calls) == 2
    assert result.raw == _BODY


async def test_exhausted_500s_raise_typed_error() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500, json={"error": "boom"})

    with pytest.raises(LLMProviderError) as excinfo:
        await _make_client(handler).chat_json("trader", "sys", "user")
    assert len(calls) == 3  # initial + 2 retries
    assert excinfo.value.status_code == 500


async def test_non_retryable_4xx_raises_immediately() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"error": "bad key"})

    with pytest.raises(LLMProviderError):
        await _make_client(handler).chat_json("technical", "sys", "user")
    assert len(calls) == 1


async def test_timeout_retries_then_typed_error() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectTimeout("scripted timeout")

    with pytest.raises(LLMTimeout):
        await _make_client(handler).chat_json("technical", "sys", "user")
    assert len(calls) == 3


async def test_non_json_response_is_malformed_not_leak() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>not json</html>")

    with pytest.raises(MalformedResponse):
        await _make_client(handler).chat_json("technical", "sys", "user")


async def test_missing_content_is_malformed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    with pytest.raises(MalformedResponse):
        await _make_client(handler).chat_json("technical", "sys", "user")


async def test_model_override_and_referer_headers() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["model"] = json.loads(request.content.decode())["model"]
        seen["referer"] = request.headers.get("http-referer", "")
        seen["title"] = request.headers.get("x-title", "")
        return httpx.Response(200, json=_ok_payload())

    config = AgentLLMConfig(
        openrouter_api_key="k",
        http_referer="https://example.com",
        x_title="gold-bot",
    )
    client = OpenRouterClient(config, transport=httpx.MockTransport(handler), backoff_base_s=0.0)
    result = await client.chat_json("trader", "sys", "user", model="custom/model-x")
    assert result.model == "custom/model-x"
    assert seen["model"] == "custom/model-x"
    assert seen["referer"] == "https://example.com"
    assert seen["title"] == "gold-bot"


async def test_fake_llm_serves_scripts_and_faults() -> None:
    llm = FakeLLM()
    result = await llm.chat_json("technical", "sys", "user")
    out, _ = parse_technical(result.raw)
    assert out.direction == "long"
    assert ("technical", "sys", "user") in llm.calls

    llm.script_malformed("macro")
    malformed = await llm.chat_json("macro", "sys", "user")
    with pytest.raises(MalformedResponse):
        parse_macro(malformed.raw)

    llm.script_timeout("trader")
    with pytest.raises(LLMTimeout):
        await llm.chat_json("trader", "sys", "user")
