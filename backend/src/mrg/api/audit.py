"""GET /api/audit — queryable audit_log with filters."""
from __future__ import annotations

import json
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from mrg.auth import require_auth
from mrg.db import get_db
from mrg.models import AuditLog
from mrg.schemas import AuditEntry, AuditResponse

router = APIRouter()


@router.get("/api/audit", response_model=AuditResponse)
def list_audit(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[str, Depends(require_auth)],
    component: Optional[str] = Query(None),
    level: Optional[str] = Query(None),
    since: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> AuditResponse:
    q = db.query(AuditLog)
    if component:
        q = q.filter(AuditLog.component == component)
    if level:
        q = q.filter(AuditLog.level == level)
    if since:
        q = q.filter(AuditLog.timestamp >= since)

    total = q.count()
    rows = (
        q.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    entries = []
    for r in rows:
        ctx = None
        if r.context_json:
            try:
                ctx = json.loads(r.context_json)
            except Exception:
                ctx = None
        entries.append(AuditEntry(
            ts=r.timestamp,
            component=r.component,
            level=r.level,
            message=r.message,
            context=ctx,
        ))
    return AuditResponse(rows=entries, total=total)
