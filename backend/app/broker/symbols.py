"""Role→symbol mapping and live contract metadata for this broker.

Symbol names are configuration, never logic. ``XAUUSD-VIP`` is the only gold
symbol this broker offers (plain ``XAUUSD`` does not exist), and the dollar index
is ``USDX.`` — the trailing dot is significant, because ``USDX`` and ``DX`` are
unrelated instruments on this broker and must never be substituted. Both defaults
live in ``Settings``; pass them in rather than hardcoding them at call sites.

Digits, point, contract size and volume constraints are read from ``symbol_info``
at connect time and cached in a ``SymbolRegistry``. Nothing here imports
MetaTrader5.
"""

from dataclasses import dataclass, field
from typing import Literal

from app.broker.base import BrokerClient, SymbolMissing, SymbolSpec
from app.settings import Settings

SymbolRole = Literal["gold", "dxy"]


@dataclass(frozen=True, slots=True)
class SymbolMap:
    """The configured trading symbols, addressed by role."""

    gold: str
    dxy: str

    def symbol_for(self, role: SymbolRole) -> str:
        """Return the configured symbol name for ``role``."""
        if role == "gold":
            return self.gold
        return self.dxy

    def roles(self) -> tuple[SymbolRole, ...]:
        """Return every known role."""
        return ("gold", "dxy")

    @classmethod
    def from_settings(cls, settings: Settings) -> "SymbolMap":
        """Build the map from the configured symbol names."""
        return cls(gold=settings.mt5_symbol_gold, dxy=settings.mt5_symbol_dxy)


@dataclass(slots=True)
class SymbolRegistry:
    """Cache of contract metadata keyed by the broker's exact symbol name.

    Populated at connect time via ``load`` (or the ``set_spec`` mutator) so later
    phases never re-query the terminal for static metadata.
    """

    symbol_map: SymbolMap
    _specs: dict[str, SymbolSpec] = field(default_factory=dict)

    def get_spec(self, symbol: str) -> SymbolSpec:
        """Return the cached metadata for ``symbol``; raise if it was never loaded."""
        spec = self._specs.get(symbol)
        if spec is None:
            raise SymbolMissing(f"No contract metadata loaded for symbol {symbol!r}")
        return spec

    def set_spec(self, spec: SymbolSpec) -> None:
        """Store (or replace) the metadata for a symbol, keyed by its name."""
        self._specs[spec.symbol] = spec

    def spec_for(self, role: SymbolRole) -> SymbolSpec:
        """Return the metadata for a configured role; raise if it is not loaded."""
        return self.get_spec(self.symbol_map.symbol_for(role))

    def has(self, symbol: str) -> bool:
        """Return True when metadata for ``symbol`` has been loaded."""
        return symbol in self._specs

    async def load(self, client: BrokerClient, role: SymbolRole) -> SymbolSpec:
        """Select the symbol via the broker and cache its live metadata."""
        spec = await client.ensure_symbol(self.symbol_map.symbol_for(role))
        self.set_spec(spec)
        return spec


__all__ = ["SymbolMap", "SymbolRegistry", "SymbolRole"]
