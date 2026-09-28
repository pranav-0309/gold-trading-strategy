"""P0-6 hygiene fixes: prompt-version bump, calibrated price table, honest news flag.

Owned by the P0-6 change; kept separate from the shared pipeline/llm-cost suites
so an unrelated refactor cannot silently drop these pins. Zero network.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_agents_nodes import (
    make_bar_bundle,
    make_calendar,
    make_forecast_ok,
    make_news,
    make_risk_inputs,
    make_setup,
    script_forecast_ok,
)
from test_pipeline_runner import FakeDB

from app.llm.config import (
    DEFAULT_MODEL,
    PRICE_PER_1K_COMPLETION_USD,
    PRICE_PER_1K_PROMPT_USD,
    PROMPT_VERSION,
    AgentLLMConfig,
)
from app.llm.fake import FakeLLM
from app.news.cache import NewsResult
from app.services.pipeline import _load_news, run_pipeline_for_setup
from app.timeutil import now_utc


def _harness(**overrides: Any) -> dict[str, Any]:
    """Zero-IO bundle: frozen forecast/calendar/news/risk + a scripted FakeLLM."""
    kwargs: dict[str, Any] = {
        "db": FakeDB(),
        "llm": FakeLLM(),
        "forecast": make_forecast_ok(),
        "calendar_snapshot": make_calendar(),
        "news": make_news(),
        "risk_inputs": make_risk_inputs(),
    }
    kwargs.update(overrides)
    if isinstance(kwargs.get("llm"), FakeLLM):
        script_forecast_ok(kwargs["llm"])
    return kwargs


# --- 1. PROMPT_VERSION bump ---------------------------------------------------


def test_prompt_version_is_bumped_to_v2() -> None:
    assert PROMPT_VERSION == "phase4-v2"


def test_prompt_version_is_pinned_into_config() -> None:
    # from_env()/from_settings() deliberately ignore any env override (I4):
    # the audit pin tracks the constant only.
    assert AgentLLMConfig().prompt_version == PROMPT_VERSION


# --- 2. calibrated price table ------------------------------------------------


def test_price_constants_are_calibrated_not_sonnet_class() -> None:
    assert PRICE_PER_1K_PROMPT_USD == 0.00015
    assert PRICE_PER_1K_COMPLETION_USD == 0.0005


def test_cost_usd_uses_calibrated_rates_for_default_model() -> None:
    config = AgentLLMConfig()
    # 1K prompt + 1K completion on the default model costs rp + rc.
    assert config.cost_usd(DEFAULT_MODEL, 1000, 1000) == pytest.approx(
        PRICE_PER_1K_PROMPT_USD + PRICE_PER_1K_COMPLETION_USD
    )


def test_price_table_override_still_wins_over_flat_rates() -> None:
    config = AgentLLMConfig(price_table={"custom/model": (1.0, 2.0)})
    assert config.cost_usd("custom/model", 1000, 1000) == pytest.approx(3.0)
    # Unlisted models keep falling back to the flat calibrated rates.
    assert config.cost_usd(DEFAULT_MODEL, 1000, 1000) == pytest.approx(
        PRICE_PER_1K_PROMPT_USD + PRICE_PER_1K_COMPLETION_USD
    )


# --- 3. _load_news is honest --------------------------------------------------


async def test_load_news_is_non_degraded_empty() -> None:
    result = await _load_news(db=None, now=now_utc())
    assert isinstance(result, NewsResult)
    assert result.headlines == ()
    assert result.degraded is False
    assert result.degraded_reason is None
    assert result.from_cache is False
    assert result.as_of is None


async def test_pipeline_without_injected_news_is_not_degraded() -> None:
    """The bare stub path must not force the audit-only degraded flag on."""
    harness = _harness()
    del harness["news"]
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.news_degraded is False


async def test_pipeline_keeps_injected_degraded_news() -> None:
    """A caller-supplied degraded NewsResult must still be reported as such."""
    harness = _harness(
        news=NewsResult(
            headlines=(),
            degraded=True,
            degraded_reason="source-down",
            from_cache=False,
            as_of=None,
        )
    )
    summary = await run_pipeline_for_setup(make_setup(), make_bar_bundle(), **harness)
    assert summary.news_degraded is True
