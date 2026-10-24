"""Backtest run repository read-path tests.

A run cancelled by an ad-hoc script stored ``error`` as a plain string; the
document model rejected it and one malformed row 500'd the whole run history
(``GET /api/backtests``). Legacy rows are coerced to the contract shape.
"""

from __future__ import annotations

from typing import Any

from app.backtest.repository import BacktestRunDoc, BacktestRunRepository
from app.db.client import MongoDatabase

LEGACY_ERROR = "cancelled: local analysis script timeout"


def _doc(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "run-1",
        "params": {},
        "strategyParams": {},
        "costs": {},
        "blockedWindows": [],
        "provenance": {},
        "status": "cancelled",
        "progress": 0.5,
        "startedAt": 1,
    }
    base.update(overrides)
    return base


def test_legacy_string_error_is_coerced_to_the_contract_shape() -> None:
    doc = BacktestRunDoc.model_validate(_doc(error=LEGACY_ERROR))
    assert doc.error == {"code": "CANCELLED", "message": "local analysis script timeout"}


def test_error_without_a_code_prefix_falls_back_to_a_generic_code() -> None:
    doc = BacktestRunDoc.model_validate(_doc(error="boom"))
    assert doc.error == {"code": "ERROR", "message": "boom"}


async def test_legacy_row_does_not_break_the_run_list(test_db: MongoDatabase) -> None:
    await test_db["backtest_runs"].insert_one(
        {**_doc(), "_id": "run-legacy", "error": LEGACY_ERROR}
    )
    runs = await BacktestRunRepository(test_db).list_recent()
    assert len(runs) == 1
    assert runs[0].error == {"code": "CANCELLED", "message": "local analysis script timeout"}
