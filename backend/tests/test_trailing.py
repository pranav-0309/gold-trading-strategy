"""ATR trailing-stop + break-even calculator tests (plan §5.5, §12 row)."""

from __future__ import annotations

from app.risk.trailing import compute_trailing_stop

ENTRY = 2650.0
ATR = 2.0  # SL distance default = 3.0 (1.5x); 1R = 3.0; BE buffer = 10pts*0.01 = 0.10


def test_below_1r_holds() -> None:
    assert (
        compute_trailing_stop(
            entry=ENTRY,
            current=ENTRY + 2.0,
            direction="long",
            entry_atr=ATR,
            excursion=ENTRY + 2.0,
        )
        is None
    )


def test_break_even_move_exact_at_1r_long() -> None:
    got = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY + 3.0,
        direction="long",
        entry_atr=ATR,
        excursion=ENTRY + 3.0,
    )
    assert got == ENTRY + 0.10


def test_break_even_move_exact_at_1r_short() -> None:
    got = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY - 3.0,
        direction="short",
        entry_atr=ATR,
        excursion=ENTRY - 3.0,
    )
    assert got == ENTRY - 0.10


def test_atr_trail_beyond_1r_long() -> None:
    # excursion +10 → trail = 2660 - 2*2.0 = 2656 > BE 2650.10
    got = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY + 9.0,
        direction="long",
        entry_atr=ATR,
        excursion=ENTRY + 10.0,
    )
    assert got == ENTRY + 10.0 - ATR * 2.0


def test_atr_trail_beyond_1r_short() -> None:
    got = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY - 9.0,
        direction="short",
        entry_atr=ATR,
        excursion=ENTRY - 10.0,
    )
    assert got == ENTRY - 10.0 + ATR * 2.0


def test_ratchet_never_loosens_long() -> None:
    first = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY + 9.0,
        direction="long",
        entry_atr=ATR,
        excursion=ENTRY + 10.0,
    )
    assert first is not None
    # Price falls back; ratchet against prior SL must hold the higher level.
    second = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY + 4.0,
        direction="long",
        entry_atr=ATR,
        excursion=ENTRY + 10.0,
        current_sl=first,
    )
    assert second == first


def test_ratchet_never_loosens_short() -> None:
    first = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY - 9.0,
        direction="short",
        entry_atr=ATR,
        excursion=ENTRY - 10.0,
    )
    assert first is not None
    second = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY - 4.0,
        direction="short",
        entry_atr=ATR,
        excursion=ENTRY - 10.0,
        current_sl=first,
    )
    assert second == first


def test_disabled_flag_holds() -> None:
    got = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY + 10.0,
        direction="long",
        entry_atr=ATR,
        excursion=ENTRY + 10.0,
        enabled=False,
    )
    assert got is None


def test_custom_multipliers() -> None:
    got = compute_trailing_stop(
        entry=ENTRY,
        current=ENTRY + 12.0,
        direction="long",
        entry_atr=ATR,
        excursion=ENTRY + 12.0,
        atr_trail_multiplier=1.0,
        break_even_buffer_points=20.0,
    )
    assert got == ENTRY + 12.0 - ATR * 1.0


def test_explicit_sl_distance_overrides_default() -> None:
    # SL 5.0 → 1R at +5; excursion +4 has not reached 1R → hold.
    assert (
        compute_trailing_stop(
            entry=ENTRY,
            current=ENTRY + 4.0,
            direction="long",
            entry_atr=ATR,
            excursion=ENTRY + 4.0,
            sl_distance=5.0,
        )
        is None
    )
