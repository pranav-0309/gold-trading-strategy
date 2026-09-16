"""Account snapshot endpoint.

Thin by design: the broker snapshot and the runtime/config derivations are owned
by :class:`~app.services.account.AccountService`, so this route only gathers the
inputs and hands them over. Broker failures are not caught here — the global
handler in :mod:`app.api.errors` renders them as the 503 envelope.
"""

from fastapi import APIRouter, Depends

from app.api.deps import ContextDep, require_auth
from app.broker.base import SymbolSpec
from app.db.models import AccountSummary

router = APIRouter(prefix="/api/account", tags=["account"], dependencies=[Depends(require_auth)])


@router.get("/summary", response_model=AccountSummary)
async def account_summary(ctx: ContextDep) -> AccountSummary:
    """Return the account snapshot with the risk gates the UI renders.

    Only positions whose symbol has cached contract metadata are passed to the
    service; a missing spec is skipped rather than raising, because
    ``AccountService`` already tolerates it (and logs a warning) and one unknown
    symbol must not fail the whole snapshot.
    """
    account = await ctx.broker.account_info()
    positions = await ctx.broker.positions()
    specs: dict[str, SymbolSpec] = {}
    for position in positions:
        if ctx.symbol_registry.has(position.symbol):
            specs[position.symbol] = ctx.symbol_registry.get_spec(position.symbol)
    return await ctx.account.summarize(account, positions, specs)


__all__ = ["router"]
