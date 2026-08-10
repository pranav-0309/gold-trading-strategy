"""reconcile_positions must fire alerts.send('reconciliation_mismatch', ...) on status != OK."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from mrg.live import reconcile


async def test_reconcile_fires_alert_on_warn(db_session) -> None:
    """When reconcile produces mismatches (status != OK), alerts.send fires."""
    from mrg.alerts import dispatcher
    from mrg.models import Position

    # Seed a local live position with no OANDA counterpart → mismatch
    db_session.add(Position(
        id="pos-test-1",
        opened_at="2026-08-09T00:00:00Z",
        closed_at=None,
        side="LONG",
        original_units=5,
        remaining_units=5,
        entry_price=2390.0,
        exit_price=None,
        initial_stop=2380.0,
        current_stop=2380.0,
        trim_count=0,
        realized_pnl=None,
        regime_at_entry="BULL",
        regime_at_exit=None,
        run_id=None,
        mode="live",
        oanda_order_id=None,  # no matching OANDA order
    ))
    db_session.commit()

    mock_oanda = MagicMock()
    mock_oanda.get_positions = AsyncMock(return_value=[])  # no OANDA positions
    mock_oanda.get_pending_orders = AsyncMock(return_value=[])

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        result = await reconcile.reconcile_positions(db_session, mock_oanda)

    # Local-only position with no OANDA counterpart → status is WARN or CRITICAL
    assert result.status != "OK", f"expected non-OK status, got {result.status}"
    assert mock_send.call_count == 1
    args = mock_send.call_args.args
    assert args[0] == "reconciliation_mismatch"
    assert args[1]["status"] == result.status


async def test_reconcile_does_not_alert_on_ok(db_session) -> None:
    """When reconcile is clean (no positions at all), no alert."""
    from mrg.alerts import dispatcher

    mock_oanda = MagicMock()
    mock_oanda.get_positions = AsyncMock(return_value=[])  # empty
    mock_oanda.get_pending_orders = AsyncMock(return_value=[])

    with patch.object(dispatcher, "send", new=AsyncMock()) as mock_send:
        result = await reconcile.reconcile_positions(db_session, mock_oanda)

    # No local positions, no OANDA positions → status is OK
    assert result.status == "OK", f"expected OK, got {result.status}"
    assert mock_send.call_count == 0
