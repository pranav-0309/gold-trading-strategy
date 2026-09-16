"""Simulated fill-cost model for backtests (pure, no IO).

The defaults below are ESTIMATES from typical VT Markets XAUUSD-VIP demo
conditions — not broker facts. They must be re-measured live in Phase 5 and
rerun once measured values exist (see ``docs/plans/phase-3-risk-backtest.md``
§8/§16). Every backtest run records the per-run values it actually used, and
both knobs are configurable per run.

Model: each simulated fill crosses half the spread plus one side of slippage.
A round trip therefore costs ``spread + 2 * slippage`` in price terms, plus
any per-side commission in account currency.
"""

from dataclasses import dataclass
from typing import Literal

#: Estimated XAUUSD-VIP spread in USD (price distance). ESTIMATE, not a fact.
DEFAULT_SPREAD_USD = 0.35
#: Estimated slippage per side in USD (price distance). ESTIMATE, not a fact.
DEFAULT_SLIPPAGE_USD = 0.10
#: XAUUSD contract size: 1.0 lot = 100 ounces, so a $1 price move = $100/lot.
GOLD_CONTRACT_SIZE = 100.0

Direction = Literal["long", "short"]


@dataclass(frozen=True)
class CostConfig:
    """Per-run fill-cost parameters."""

    spread_usd: float = DEFAULT_SPREAD_USD
    slippage_usd_per_side: float = DEFAULT_SLIPPAGE_USD
    commission_usd_per_side: float = 0.0

    def __post_init__(self) -> None:
        if self.spread_usd < 0 or self.slippage_usd_per_side < 0:
            raise ValueError("spread and slippage must be non-negative")
        if self.commission_usd_per_side < 0:
            raise ValueError("commission must be non-negative")


def per_side_price_cost(config: CostConfig) -> float:
    """Price worsening applied to one fill: half-spread + one side of slippage."""
    return config.spread_usd / 2 + config.slippage_usd_per_side


def round_trip_price_cost(config: CostConfig) -> float:
    """Round-trip cost in price terms: ``spread + 2 * slippage``."""
    return config.spread_usd + 2 * config.slippage_usd_per_side


def round_trip_usd_cost(
    lots: float, config: CostConfig, contract_size: float = GOLD_CONTRACT_SIZE
) -> float:
    """Round-trip cost in account USD for a trade of ``lots``.

    Price costs scale with size (``price-distance * lots * contract-size``);
    commission is already in USD and is charged once per side.
    """
    if lots < 0:
        raise ValueError("lots must be non-negative")
    return round_trip_price_cost(config) * lots * contract_size + 2 * config.commission_usd_per_side


def entry_fill_price(mid_price: float, direction: Direction, config: CostConfig) -> float:
    """Worsen a mid-price into a simulated entry fill.

    Longs pay the ask (mid + cost); shorts receive the bid (mid - cost).
    Commission does not affect the fill price — it is accounted in USD.
    """
    worsening = per_side_price_cost(config)
    return mid_price + worsening if direction == "long" else mid_price - worsening


def exit_fill_price(mid_price: float, direction: Direction, config: CostConfig) -> float:
    """Worsen a mid-price into a simulated exit fill (mirror of entry)."""
    worsening = per_side_price_cost(config)
    return mid_price - worsening if direction == "long" else mid_price + worsening


__all__ = [
    "DEFAULT_SLIPPAGE_USD",
    "DEFAULT_SPREAD_USD",
    "GOLD_CONTRACT_SIZE",
    "CostConfig",
    "Direction",
    "entry_fill_price",
    "exit_fill_price",
    "per_side_price_cost",
    "round_trip_price_cost",
    "round_trip_usd_cost",
]
