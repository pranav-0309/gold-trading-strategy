"""Map MT5 account/position data plus runtime state onto the contract DTOs.

Derivations (all documented on :meth:`AccountService.summarize`):

* ``balance`` / ``equity`` come straight from :class:`AccountData`.
* ``openRiskPct`` is the sum over open positions of
  ``abs(entry - sl) * contract_size * lots / equity * 100``. A position with no
  stop loss (``sl == 0``) contributes 0: an unprotected position has no defined
  risk to count. A position whose symbol has no :class:`SymbolSpec` also
  contributes 0, and a warning is logged so the missing spec is visible.
* ``dailyPnl`` is ``equity - dayBaseline``, or 0.0 before the first baseline.
* ``drawdownPct`` comes from :class:`RuntimeStateService` (floored at 0).
* ``dailyLossCapPct``, ``drawdownGatePct`` and ``openRiskCapPct`` are read from
  the current :class:`RiskConfig`; they are never hardcoded here.
"""

import logging
from collections.abc import Mapping, Sequence

from app.broker.base import AccountData, PositionData, SymbolSpec
from app.db.models import AccountSummary, Position
from app.logging_setup import log_extra
from app.services.config_service import ConfigService
from app.services.runtime_state import RuntimeStateService

logger = logging.getLogger(__name__)


class AccountService:
    """Builds the account snapshot and position DTOs the frontend consumes."""

    def __init__(self, runtime: RuntimeStateService, config: ConfigService) -> None:
        self._runtime = runtime
        self._config = config

    async def summarize(
        self,
        account: AccountData,
        positions: Sequence[PositionData],
        specs: Mapping[str, SymbolSpec],
    ) -> AccountSummary:
        """Build an :class:`AccountSummary` from the broker snapshot and runtime state.

        ``openRiskPct`` is the aggregate stop distance expressed as a percentage of
        equity; positions without an SL or without a known spec contribute 0 (the
        latter logs a warning). ``dailyPnl`` is measured against the runtime day
        baseline, and the three gate percentages come from the current config.
        """
        equity = account.equity
        open_risk_pct = 0.0
        if equity > 0:
            for position in positions:
                if position.sl == 0:
                    continue
                spec = specs.get(position.symbol)
                if spec is None:
                    logger.warning(
                        "Missing symbol spec; position excluded from open risk",
                        extra=log_extra(symbol=position.symbol, ticket=position.ticket),
                    )
                    continue
                open_risk_pct += (
                    abs(position.price_open - position.sl)
                    * spec.contract_size
                    * position.volume
                    / equity
                    * 100
                )
        baseline = self._runtime.day_baseline
        daily_pnl = 0.0 if baseline is None else equity - baseline
        cfg = await self._config.get()
        return AccountSummary(
            balance=account.balance,
            equity=equity,
            openRiskPct=open_risk_pct,
            dailyPnl=daily_pnl,
            dailyLossCapPct=cfg.dailyLossCapPct,
            drawdownPct=self._runtime.drawdown_pct(equity),
            drawdownGatePct=cfg.drawdownGatePct,
            openRiskCapPct=cfg.openRiskCapPct,
        )

    def to_position(self, p: PositionData, current_price: float, equity: float) -> Position:
        """Map one broker position onto the contract :class:`Position`.

        ``pnl`` is ``profit + swap``; ``pnlPct`` is that value as a percentage of
        equity, or 0.0 when equity is not positive.
        """
        pnl = p.profit + p.swap
        pnl_pct = pnl / equity * 100 if equity > 0 else 0.0
        return Position(
            id=str(p.ticket),
            direction=p.side,
            lots=p.volume,
            entry=p.price_open,
            sl=p.sl,
            tp=p.tp,
            openedAt=p.time_ms,
            currentPrice=current_price,
            pnl=pnl,
            pnlPct=pnl_pct,
        )


__all__ = ["AccountService"]
