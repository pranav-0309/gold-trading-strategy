"""Detector-only decision audit log: record, dedup, outcome link, fail-open."""

from __future__ import annotations

from app.db.client import MongoDatabase
from app.db.models import DecisionDoc
from app.db.repositories import DecisionRepository
from app.live.decisions import DecisionLog
from app.timeutil import epoch_ms_to_utc

TS = 1_755_000_000_000


class FakeRepo:
    """In-memory DecisionRepository double; can be forced to fail."""

    def __init__(self) -> None:
        self.docs: list[DecisionDoc] = []
        self.links: list[tuple[str, dict[str, object]]] = []
        self.fail = False

    async def upsert(self, doc: DecisionDoc) -> bool:
        if self.fail:
            raise RuntimeError("mongo down")
        self.docs.append(doc)
        return True

    async def link_outcome(self, setup_id: str, **kwargs: object) -> bool:
        if self.fail:
            raise RuntimeError("mongo down")
        self.links.append((setup_id, kwargs))
        return True


async def test_record_merges_scan_context() -> None:
    repo = FakeRepo()
    log = DecisionLog(repo)

    await log.record(
        cycle=7,
        timestamp_ms=TS,
        setup_id="M15@1755000000",
        reason="trade-filled",
        detail="ticket=777",
        context={
            "symbol": "XAUUSD-VIP",
            "timeframe": "M15",
            "bias": "long",
            "direction": "long",
            "trigger_price": 2650.0,
            "atr": 2.0,
            "session": "london",
            "traded": True,
            "trade_id": "777",
        },
    )

    doc = repo.docs[0]
    assert doc.setupId == "M15@1755000000"
    assert doc.triggeredAt == TS
    assert doc.symbol == "XAUUSD-VIP"
    assert doc.cycle == 7
    assert doc.reason == "trade-filled"
    assert doc.bias == "long"
    assert doc.direction == "long"
    assert doc.triggerPrice == 2650.0
    assert doc.atr == 2.0
    assert doc.session == "london"
    assert doc.traded is True
    assert doc.tradeId == "777"


async def test_record_carries_the_entry_judge_fields() -> None:
    repo = FakeRepo()
    log = DecisionLog(repo)
    judge = {
        "mode": "live",
        "direction": "no_trade",
        "confidence": 0.3,
        "reason": "chop",
        "model": "typesafe-ai/jev-1.14.0",
        "promptHash": "abc123",
    }

    await log.record(
        cycle=0,
        timestamp_ms=TS,
        setup_id="ST@2026-10-27",
        reason="st-skip",
        gate="judge-no-trade",
        context={"symbol": "XAUUSD-VIP", "traded": False},
        judge=judge,
    )
    await log.record(
        cycle=0,
        timestamp_ms=TS + 1,
        setup_id="ST@2026-10-28",
        reason="st-filled",
        context={"symbol": "XAUUSD-VIP", "traded": True},
        judge={**judge, "direction": "long", "confidence": 0.7},
    )
    await log.record(cycle=1, timestamp_ms=TS + 2, setup_id="M15@1", reason="no-setup")

    skip, filled, unjudged = repo.docs
    assert (skip.entryJudgeMode, skip.entryJudgeDirection) == ("live", "no_trade")
    assert skip.entryJudgeConfidence == 0.3
    assert skip.entryJudgeReason == "chop"
    assert skip.entryJudgeModel == "typesafe-ai/jev-1.14.0"
    assert skip.entryJudgePromptHash == "abc123"
    assert (filled.entryJudgeDirection, filled.entryJudgeConfidence) == ("long", 0.7)
    assert filled.entryJudgePromptHash == "abc123"
    for field in (
        "entryJudgeMode",
        "entryJudgeDirection",
        "entryJudgeConfidence",
        "entryJudgeReason",
        "entryJudgeModel",
        "entryJudgePromptHash",
    ):
        assert getattr(unjudged, field) is None


async def test_record_without_setup_uses_a_synthetic_id() -> None:
    repo = FakeRepo()
    await DecisionLog(repo).record(
        cycle=1, timestamp_ms=TS, setup_id=None, reason="no-setup", detail="no-level-touch"
    )
    assert repo.docs[0].setupId == f"scan@{TS}"
    assert repo.docs[0].reason == "no-setup"


async def test_record_duplicate_uses_a_separate_id() -> None:
    repo = FakeRepo()
    await DecisionLog(repo).record(
        cycle=1, timestamp_ms=TS, setup_id="M15@1", reason="setup-duplicate"
    )
    assert repo.docs[0].setupId == f"M15@1@dup@{TS}"


async def test_record_no_setup_uses_the_trigger_bar_id() -> None:
    repo = FakeRepo()
    await DecisionLog(repo).record(
        cycle=1,
        timestamp_ms=TS,
        setup_id=None,
        reason="no-setup",
        context={"trigger_ms": 1_755_000_900_000},
    )
    assert repo.docs[0].setupId == "scan@1755000900000"


async def test_record_and_link_are_fail_open() -> None:
    repo = FakeRepo()
    repo.fail = True
    log = DecisionLog(repo)

    await log.record(cycle=1, timestamp_ms=TS, setup_id="s", reason="no-setup")
    await log.link_outcome("s", trade_id="1", outcome="win", r_multiple=2.0, mfe=10.0, mae=2.0)
    # No exception escaped; the loop stays alive.


async def test_link_outcome_carries_the_close_fields() -> None:
    repo = FakeRepo()
    log = DecisionLog(repo)

    await log.link_outcome(
        "M15@1",
        trade_id="777",
        outcome="win",
        r_multiple=1.4,
        mfe=12.0,
        mae=3.0,
        close_reason="time-stop",
        time_stop_bars=16,
        time_stop_r=0.8,
        jev_hold_probability=0.7,
    )

    setup_id, kwargs = repo.links[0]
    assert setup_id == "M15@1"
    assert kwargs["trade_id"] == "777"
    assert kwargs["outcome"] == "win"
    assert kwargs["r_multiple"] == 1.4
    assert kwargs["mfe"] == 12.0
    assert kwargs["mae"] == 3.0
    assert kwargs["close_reason"] == "time-stop"
    assert kwargs["time_stop_bars"] == 16
    assert kwargs["time_stop_r"] == 0.8
    assert kwargs["jev_hold_probability"] == 0.7


async def test_repository_upserts_dedups_and_links(test_db: MongoDatabase) -> None:
    repo = DecisionRepository(test_db)
    doc = DecisionDoc(
        setupId="M15@1",
        triggeredAt=TS,
        ts=epoch_ms_to_utc(TS),
        symbol="XAUUSD-VIP",
        reason="trade-filled",
    )

    assert await repo.upsert(doc) is True
    assert await repo.upsert(doc.model_copy(update={"reason": "trade-filled-v2"})) is True

    rows = await repo.list_recent()
    assert len(rows) == 1
    assert rows[0]["setupId"] == "M15@1"
    assert rows[0]["reason"] == "trade-filled-v2"

    linked = await repo.link_outcome(
        "M15@1",
        trade_id="777",
        outcome="win",
        r_multiple=2.0,
        mfe=10.0,
        mae=2.0,
        close_reason="time-stop",
        time_stop_bars=16,
        time_stop_r=0.8,
    )
    assert linked is True
    row = (await repo.list_recent())[0]
    assert row["traded"] is True
    assert row["tradeId"] == "777"
    assert row["outcome"] == "win"
    assert row["rMultiple"] == 2.0
    assert row["timeStopBars"] == 16
    assert row["timeStopR"] == 0.8
    assert row["closeReason"] == "time-stop"

    assert (
        await repo.link_outcome(
            "missing", trade_id="1", outcome="loss", r_multiple=-1.0, mfe=0.0, mae=3.0
        )
        is False
    )


async def test_duplicate_upsert_preserves_a_linked_outcome(test_db: MongoDatabase) -> None:
    repo = DecisionRepository(test_db)
    fill = DecisionDoc(
        setupId="M15@1",
        triggeredAt=TS,
        ts=epoch_ms_to_utc(TS),
        symbol="XAUUSD-VIP",
        reason="trade-filled",
        traded=True,
        tradeId="777",
    )
    assert await repo.upsert(fill) is True
    assert await repo.link_outcome(
        "M15@1",
        trade_id="777",
        outcome="win",
        r_multiple=2.0,
        mfe=10.0,
        mae=2.0,
        close_reason="time-stop",
        time_stop_bars=16,
        time_stop_r=0.8,
    )

    # A later duplicate scan for the same setup must not wipe the outcome.
    assert (
        await repo.upsert(
            DecisionDoc(
                setupId="M15@1",
                triggeredAt=TS + 1,
                ts=epoch_ms_to_utc(TS + 1),
                symbol="XAUUSD-VIP",
                reason="setup-duplicate",
                traded=False,
            )
        )
        is True
    )
    row = (await repo.list_recent())[0]
    assert row["reason"] == "setup-duplicate"
    assert row["traded"] is True
    assert row["tradeId"] == "777"
    assert row["outcome"] == "win"
    assert row["rMultiple"] == 2.0
    assert row["timeStopBars"] == 16
    assert row["timeStopR"] == 0.8


async def test_skip_then_fill_promotes_the_trade_fields(test_db: MongoDatabase) -> None:
    repo = DecisionRepository(test_db)
    await repo.upsert(
        DecisionDoc(
            setupId="M15@9",
            triggeredAt=TS,
            ts=epoch_ms_to_utc(TS),
            reason="no-setup",
            traded=False,
        )
    )
    await repo.upsert(
        DecisionDoc(
            setupId="M15@9",
            triggeredAt=TS + 1,
            ts=epoch_ms_to_utc(TS + 1),
            reason="trade-filled",
            traded=True,
            tradeId="888",
        )
    )
    row = (await repo.list_recent())[0]
    assert row["reason"] == "trade-filled"
    assert row["traded"] is True
    assert row["tradeId"] == "888"


async def test_repository_list_recent_is_newest_first(test_db: MongoDatabase) -> None:
    repo = DecisionRepository(test_db)
    for index in range(3):
        await repo.upsert(
            DecisionDoc(
                setupId=f"M15@{index}",
                triggeredAt=TS + index,
                ts=epoch_ms_to_utc(TS + index),
                reason="no-setup",
            )
        )
    rows = await repo.list_recent(limit=2)
    assert [row["setupId"] for row in rows] == ["M15@2", "M15@1"]
    assert await repo.list_recent(limit=0) == []
