"""Wiring seams for the opt-in session-transition strategy (plan §6.3, §9.3).

Two owners, two slots: the ST runner is its own supervised task, and the core
scheduler's ticket list must not see ST legs. Source checks pin the wiring that
a FakeBroker cannot exercise (task creation, shutdown ordering).
"""

import inspect

from app import main


def test_core_tickets_excludes_session_transition_legs() -> None:
    legs = [
        {"ticket": "1", "direction": "long", "method": "detector_only"},
        {"ticket": "2", "direction": "short", "method": "session_transition"},
        {"ticket": "3", "method": "session_transition"},
    ]
    assert main._core_tickets(legs) == [("1", "long")]


def test_core_tickets_keeps_untagged_and_adopted_legs() -> None:
    legs = [
        {"ticket": "10", "direction": "short", "method": None},
        {"ticket": "11", "direction": "long"},
        {"ticket": "12", "method": None},
    ]
    assert main._core_tickets(legs) == [
        ("10", "short"),
        ("11", "long"),
        "12",
    ]


def test_core_tickets_skips_empty_tickets_and_unknown_directions() -> None:
    legs = [
        {"ticket": "", "direction": "long"},
        {"direction": "long"},
        {"ticket": "20", "direction": "flat"},
        {"ticket": "21", "direction": None},
    ]
    assert main._core_tickets(legs) == ["20", "21"]


def test_wire_live_loop_builds_and_owns_the_st_task() -> None:
    source = inspect.getsource(main._wire_live_loop)
    assert "SessionTransitionRunner(" in source
    assert "app.state.session_transition_task" in source
    assert "loop_ok_fn=" in source


def test_lifespan_cancels_st_task_before_the_loop_task() -> None:
    source = inspect.getsource(main.lifespan)
    assert "session_transition_task" in source
    assert source.index("st_task.cancel()") < source.index("loop_task.cancel()")


def test_cycle_once_uses_the_core_ticket_filter() -> None:
    # _cycle_once is nested inside _wire_live_loop, so slice it out by hand.
    source = inspect.getsource(main._wire_live_loop)
    cycle = source[source.index("async def _cycle_once") : source.index("async def _run_forever")]
    assert "tickets = _core_tickets(open_legs)" in cycle
    assert "tickets = []" not in cycle
