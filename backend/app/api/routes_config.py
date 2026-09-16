"""Risk-config read/write and the config audit trail.

All three routes delegate to :class:`~app.services.config_service.ConfigService`;
no diffing or validation is re-implemented here. ``RiskConfig`` already carries the
pydantic bounds, so an out-of-range value is rejected by FastAPI with a 422 before
the service is reached.

The version list is read through :class:`~app.db.repositories.ConfigVersionRepository`.
``AppContext`` does not expose that repository (it exposes only ``config``, the
service), so the route constructs one over ``ctx.db`` — the repositories module
documents that repositories are cheap to construct wherever they are needed and
hold no global state. This avoids editing ``deps.py``, which another workstream
owns.

Stored version documents carry no ``id`` field (the service mints a fresh one for
the save response), so the list route derives a stable id from the document's own
content: the same audit row always renders with the same id across reads.
"""

import hashlib

from fastapi import APIRouter, Depends, Query

from app.api.deps import ContextDep, require_auth
from app.db.models import ConfigVersion, ContractModel, RiskConfig
from app.db.repositories import ConfigVersionRepository

router = APIRouter(prefix="/api", tags=["config"], dependencies=[Depends(require_auth)])

DEFAULT_VERSION_LIMIT = 50
MAX_VERSION_LIMIT = 200


class RiskConfigUpdate(ContractModel):
    """Body of ``PUT /api/risk-config``: the new config plus an audit reason."""

    config: RiskConfig
    reason: str = ""


def _version_id(changed_at: int, reason: str, diffs: list[object]) -> str:
    """Derive a stable id for a stored version document.

    The audit document has no id of its own, so one is hashed from its content;
    re-reading the same row therefore yields the same id.
    """
    material = f"{changed_at}|{reason}|{diffs!r}".encode()
    return hashlib.sha1(material).hexdigest()


@router.get("/risk-config", response_model=RiskConfig)
async def get_risk_config(ctx: ContextDep) -> RiskConfig:
    """Return the current risk config, seeding defaults on first run."""
    return await ctx.config.get()


@router.put("/risk-config", response_model=ConfigVersion)
async def put_risk_config(payload: RiskConfigUpdate, ctx: ContextDep) -> ConfigVersion:
    """Persist a new risk config and return the audit entry describing the change."""
    return await ctx.config.save(payload.config, payload.reason)


@router.get("/config-versions", response_model=list[ConfigVersion])
async def list_config_versions(
    ctx: ContextDep,
    limit: int = Query(default=DEFAULT_VERSION_LIMIT, ge=1, le=MAX_VERSION_LIMIT),
) -> list[ConfigVersion]:
    """Return up to ``limit`` audited config changes, newest first."""
    documents = await ConfigVersionRepository(ctx.db).list_recent(limit)
    return [
        ConfigVersion(
            id=_version_id(document.changedAt, document.reason, list(document.diffs)),
            changedAt=document.changedAt,
            diffs=document.diffs,
            reason=document.reason,
        )
        for document in documents
    ]


__all__ = ["RiskConfigUpdate", "router"]
