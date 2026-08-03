"""Tests for the audit log helper and DB scaffolding."""

from __future__ import annotations

from sqlalchemy import inspect

from mrg import db as db_module
from mrg.audit import write as audit_write
from mrg.models import AuditLog


def test_position_run_id_column_exists(db_session) -> None:
    cols = {c["name"]: c for c in inspect(db_module.engine).get_columns("positions")}
    assert "run_id" in cols
    assert cols["run_id"]["nullable"] is True


def test_trade_run_id_column_exists(db_session) -> None:
    cols = {c["name"]: c for c in inspect(db_module.engine).get_columns("trades")}
    assert "run_id" in cols
    assert cols["run_id"]["nullable"] is True


def test_audit_writes_row(db_session) -> None:
    audit_write(
        db_session,
        component="INGEST",
        level="INFO",
        message="test_event",
        context={"k": "v"},
    )
    row = db_session.query(AuditLog).filter_by(message="test_event").first()
    assert row is not None
    assert row.component == "INGEST"
    assert row.context_json is not None
    import json

    assert json.loads(row.context_json) == {"k": "v"}


def test_db_session_round_trip(db_session) -> None:
    from mrg.models import Candle

    db_session.add(
        Candle(
            instrument="XAU_USD",
            granularity="H4",
            timestamp="2026-08-01T20:00:00+00:00",
            open=1.0,
            high=2.0,
            low=0.5,
            close=1.5,
            volume=10,
        )
    )
    db_session.commit()
    rows = db_session.query(Candle).all()
    assert len(rows) == 1
    assert rows[0].close == 1.5
