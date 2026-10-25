"""Simulated fill-cost model for backtests (pure, no IO).

Provenance of the defaults (2026-10-08, VT Markets XAUUSD-VIP demo terminal
via the MT5 Python API; details in ``docs/operations/broker-facts.md``):

- Spread = MEASURED: median of 60 live ``symbol_info_tick`` samples → 0.275 USD
  (min 0.27, max 0.28; broker ``spread`` field = 27 points).
- Slippage = ESTIMATE pending live-fill measurement: close-side measured 0.00
  from 15 matched history deal/order pairs, but entry-side slippage is NOT
  obtainable from MT5 history (market-order deals carry ``price_open = 0.0``,
  no requested price), so 0.00 is a measured lower bound, not a measurement.
  The default is a conservative non-zero estimate (0.10 USD/side) so backtests
  are not silently optimistically biased.
- Commission = MEASURED: 0.00 on every deal in the 7-day history window
  re-measured 2026-10-08 (11 deals, all commission 0.00; also zero across the
  prior 45-day history — broker charges none).
- Swap: only 1 of 11 deals in the 7-day window carried a non-zero swap
  (2.24 USD per 1.0 lot); informational only, handled by the scheduler.

Every backtest run records the per-run values it actually used, and the knobs
remain configurable per run (``CostConfig``).
"""

from dataclasses import dataclass
from typing import Literal

#: Measured XAUUSD-VIP spread in USD (price distance). Median of 60 live
#: broker ``symbol_info_tick`` samples taken 2026-10-08 (min 0.27, max 0.28,
#: live feed; broker ``spread`` field = 27 points): measured fact, not an
#: estimate.
DEFAULT_SPREAD_USD = 0.275
#: Slippage per side in USD (price distance). CONSERVATIVE ESTIMATE pending
#: live-fill measurement; historical default. The only measurable side
#: (history deals vs broker stop price, n=15, 2026-10-08) measured 0.00, but
#: entry-side slippage cannot be read from MT5 history (see module docstring),
#: so 0.0 is a lower bound, not a measurement — do not default to 0.0.
DEFAULT_SLIPPAGE_USD = 0.10
#: XAUUSD contract size: 1.0 lot = 100 ounces, so a $1 price move = $100/lot.
GOLD_CONTRACT_SIZE = 100.0

#: Commission per side in USD per lot. Measured 0.00 on all 11 history deals
#: over the trailing 7 days (2026-10-08): the broker charges no commission.
COMMISSION_MEASURED_USD_PER_SIDE = 0.0

Direction = Literal["long", "short"]


@dataclass(frozen=True)
class CostConfig:
    """Per-run fill-cost parameters.

    Defaults (see module docstring and ``docs/operations/broker-facts.md``):
    spread = measured, slippage = conservative ESTIMATE pending live-fill
    measurement, commission = measured; override per run to stress-test
    cost sensitivity.
    """

    spread_usd: float = DEFAULT_SPREAD_USD
    slippage_usd_per_side: float = DEFAULT_SLIPPAGE_USD
    commission_usd_per_side: float = COMMISSION_MEASURED_USD_PER_SIDE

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
