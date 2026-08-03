"""Backtest API: list, create, detail, and static file serve.

Per docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md §8.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from mrg import db as db_module
from mrg.auth import require_basic_auth
from mrg.db import get_db
from mrg.models import BacktestRun
from mrg.schemas import (
    BacktestRunCreated,
    BacktestRunDetail,
    BacktestRunRequest,
    BacktestRunSummary,
)
from mrg.strategy.backtest import (
    BacktestConfig,
    persist_run,
    run_rolling_oos,
    run_segmented,
)
from mrg.strategy.engine import Candle as EngineCandle
from mrg.strategy.reports import render_charts
from mrg.utils.logging import get_logger

log = get_logger("mrg.api.backtest")

router = APIRouter(prefix="/api/backtest", tags=["backtest"])

REPORTS_DIR = Path("./reports")
_SAFE_FILENAME_RE = re.compile(r"^[a-z0-9_]+\.[a-z]+$")


@router.get("/runs", response_model=list[BacktestRunSummary])
async def list_runs(
    _user=Depends(require_basic_auth),
    mode: str | None = None,
    segment: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
) -> list[BacktestRunSummary]:
    rows = (
        db.query(BacktestRun)
        .order_by(BacktestRun.started_at.desc())
        .limit(limit)
        .all()
    )
    out: list[BacktestRunSummary] = []
    for r in rows:
        cfg = _safe_load_json(r.config_json, {})
        metrics = _safe_load_json(r.metrics_json, {})
        if mode and cfg.get("mode") != mode:
            continue
        if segment and cfg.get("segment") != segment:
            continue
        out.append(
            BacktestRunSummary(
                id=r.id,
                started_at=r.started_at,
                completed_at=r.completed_at,
                status=r.status,
                mode=cfg.get("mode"),
                segment=cfg.get("segment"),
                start_date=cfg.get("start_date"),
                end_date=cfg.get("end_date"),
                profit_factor=metrics.get("profit_factor"),
                win_rate=metrics.get("win_rate"),
                max_drawdown_pct=metrics.get("max_drawdown_pct"),
                num_trades=metrics.get("num_trades"),
            )
        )
    return out


@router.post("/runs", status_code=202, response_model=BacktestRunCreated)
async def create_run(
    request: BacktestRunRequest,
    _user=Depends(require_basic_auth),
    db: Session = Depends(get_db),
) -> BacktestRunCreated:
    parent_id = str(uuid.uuid4())
    db.add(BacktestRun(
        id=parent_id,
        started_at=datetime.utcnow().isoformat(),
        status="RUNNING",
        config_json=json.dumps(request.model_dump()),
        metrics_json=None,
        error_message=None,
    ))
    db.commit()
    asyncio.create_task(_execute_run(parent_id, request))
    return BacktestRunCreated(id=parent_id, status="RUNNING")


@router.get("/runs/{run_id}", response_model=BacktestRunDetail)
async def get_run(
    run_id: str,
    _user=Depends(require_basic_auth),
    db: Session = Depends(get_db),
) -> BacktestRunDetail:
    row = db.query(BacktestRun).filter_by(id=run_id).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    cfg = _safe_load_json(row.config_json, {})
    metrics = _safe_load_json(row.metrics_json, {})
    return BacktestRunDetail(
        id=row.id,
        started_at=row.started_at,
        completed_at=row.completed_at,
        status=row.status,
        config=cfg,
        metrics=metrics,
        equity_curve=[],
        drawdown_curve=[],
        trades=[],
        signals=[],
        monthly_returns=[],
        regime_coverage={},
        by_regime_metrics={},
        error_message=row.error_message,
    )


@router.get("/runs/{run_id}/files/{filename}")
async def get_chart_file(
    run_id: str,
    filename: str,
    _user=Depends(require_basic_auth),
):
    if not _SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid filename")
    run_dir = (REPORTS_DIR / f"backtest_{run_id}").resolve()
    if not str(run_dir).startswith(str(REPORTS_DIR.resolve())):
        raise HTTPException(status_code=400, detail="Invalid run_id")
    target = (run_dir / filename).resolve()
    if not target.exists() or not str(target).startswith(str(run_dir)):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(target)


async def _execute_run(parent_id: str, request: BacktestRunRequest) -> None:
    try:
        db = db_module.SessionLocal()
        try:
            from mrg.models import Candle
            rows = db.query(Candle).filter(
                Candle.instrument == "XAU_USD", Candle.granularity == "H4"
            ).order_by(Candle.timestamp.asc()).all()
            candles = [
                EngineCandle(
                    timestamp=datetime.fromisoformat(r.timestamp.replace("Z", "+00:00")),
                    open=r.open, high=r.high, low=r.low, close=r.close, volume=r.volume,
                )
                for r in rows
            ]
        finally:
            db.close()

        cfg = BacktestConfig(
            mode=request.mode,
            start_date=date.fromisoformat(request.start_date),
            end_date=date.fromisoformat(request.end_date),
            initial_capital=request.initial_capital,
            initial_capital_small=request.initial_capital_small,
            risk_pct=request.risk_pct,
            slippage_dollars=request.slippage_dollars,
            commission_dollars=request.commission_dollars,
            rolling_oos_enabled=request.rolling_oos_enabled,
        )
        if request.rolling_oos_enabled:
            results = run_rolling_oos(cfg, candles, daily_indicators=[], events=[])
            items = [(str(i), r) for i, r in enumerate(results)]
        else:
            results = run_segmented(cfg, candles, daily_indicators=[], events=[])
            items = list(results.items())

        for name, result in items:
            seg_id = f"{parent_id}_{name}"
            result.run_id = seg_id
            db = db_module.SessionLocal()
            try:
                persist_run(seg_id, result, db)
            finally:
                db.close()
            out_dir = REPORTS_DIR / f"backtest_{seg_id}"
            render_charts(
                out_dir=out_dir,
                equity_curve=result.equity_curve,
                drawdown_curve=result.drawdown_curve,
                monthly_returns_=result.monthly_returns,
                regime_coverage=result.regime_coverage,
                by_regime_metrics=result.by_regime_metrics,
                run_id=seg_id,
            )

        db = db_module.SessionLocal()
        try:
            row = db.query(BacktestRun).filter_by(id=parent_id).one()
            row.status = "COMPLETED"
            row.completed_at = datetime.utcnow().isoformat()
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        log.exception("backtest_run_failed", parent_id=parent_id)
        db = db_module.SessionLocal()
        try:
            row = db.query(BacktestRun).filter_by(id=parent_id).one_or_none()
            if row is not None:
                row.status = "FAILED"
                row.error_message = str(exc)
                db.commit()
        finally:
            db.close()


def _safe_load_json(s: str | None, default):
    if not s:
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default
