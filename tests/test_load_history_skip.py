"""Resume logic and the write path that must not lose a chunk silently (ADR-037)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import OperationalError

from scripts.load_history import SKIP_START_SLACK_DAYS, is_complete
from src.market_data.candle_loader import CandleLoader, ChunkLoadError
from src.market_data.daily_load import load_range
from src.market_data.history_manager import HistoryManager
from src.market_data.models import Candle
from src.market_data.timeframe import Timeframe

START = datetime(2020, 1, 1, tzinfo=UTC)
NEWEST = datetime(2026, 11, 20, 23, tzinfo=UTC)


def test_complete_series_is_skipped() -> None:
    bounds = (START + timedelta(days=2), NEWEST)

    assert is_complete(bounds, start=START, newest=NEWEST)


def test_series_that_starts_later_is_loaded_again() -> None:
    # A ticker listed in 2023 starts later legitimately, but the database cannot
    # tell that apart from a load that stopped early: fetch it.
    bounds = (datetime(2023, 1, 3, tzinfo=UTC), NEWEST)

    assert not is_complete(bounds, start=START, newest=NEWEST)


def test_series_with_a_stale_tail_is_loaded_again() -> None:
    bounds = (START + timedelta(days=2), NEWEST - timedelta(days=10))

    assert not is_complete(bounds, start=START, newest=NEWEST)


def test_missing_series_is_loaded() -> None:
    assert not is_complete(None, start=START, newest=NEWEST)
    assert not is_complete((START, NEWEST), start=START, newest=None)


def test_start_slack_accepts_the_first_trading_day() -> None:
    # 2020-01-01 and 01-02 are holidays, so the series starts on 01-03.
    first = START + timedelta(days=SKIP_START_SLACK_DAYS)

    assert is_complete((first, NEWEST), start=START, newest=NEWEST)


def test_an_internal_gap_longer_than_the_halt_is_loaded_again() -> None:
    # ALRS 1h: boundaries intact, but a lost chunk left an 83-day hole.
    bounds = (START + timedelta(days=2), NEWEST)

    assert not is_complete(
        bounds, start=START, newest=NEWEST, max_gap=timedelta(days=83)
    )


def test_the_2022_halt_does_not_block_the_skip() -> None:
    # Trading stopped 2022-02-25 → 2022-03-24: 26 days, a property of the market.
    bounds = (START + timedelta(days=2), NEWEST)

    assert is_complete(
        bounds, start=START, newest=NEWEST, max_gap=timedelta(days=26)
    )


def test_a_long_suspension_does_not_block_the_skip() -> None:
    # The longest legitimate suspension in the 1h data is 30 d 15 h (ABIO, ABRD).
    bounds = (START + timedelta(days=2), NEWEST)

    assert is_complete(
        bounds, start=START, newest=NEWEST, max_gap=timedelta(days=30, hours=15)
    )


class FakeSession:
    """Records what the write path did with it; fails on `execute` when asked."""

    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def execute(self, sql: object, rows: object) -> None:
        if self.fail:
            raise OperationalError(
                "INSERT INTO market_data", {}, Exception("server closed the connection")
            )

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def make_manager(failures: int) -> tuple[HistoryManager, list[FakeSession]]:
    """HistoryManager without an engine: only the write path is under test."""
    manager = HistoryManager.__new__(HistoryManager)
    manager._cache = {}
    sessions: list[FakeSession] = []

    def factory() -> FakeSession:
        session = FakeSession(fail=len(sessions) < failures)
        sessions.append(session)
        return session

    manager.Session = factory  # type: ignore[assignment]
    return manager, sessions


def hourly_candles(count: int) -> list[Candle]:
    return [
        Candle(
            open_time=START + timedelta(hours=index),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=1000,
        )
        for index in range(count)
    ]


def test_save_retries_once_and_succeeds() -> None:
    manager, sessions = make_manager(failures=1)

    manager._save_candles_to_db("FIGI", "TEST", Timeframe.H1, hourly_candles(3))

    assert len(sessions) == 2
    assert sessions[0].rolled_back and sessions[0].closed
    assert sessions[1].committed and sessions[1].closed


def test_save_raises_when_both_attempts_fail() -> None:
    manager, sessions = make_manager(failures=2)

    with pytest.raises(OperationalError):
        manager._save_candles_to_db("FIGI", "TEST", Timeframe.H1, hourly_candles(3))

    assert len(sessions) == 2
    assert all(session.closed for session in sessions)


class FakeBroker:
    def __init__(self, candles: list[Candle]) -> None:
        self.candles = candles

    def get_candles(
        self, figi: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Candle]:
        return [candle for candle in self.candles if start <= candle.open_time <= end]

    def get_instrument_by_figi(self, figi: str) -> dict[str, str]:
        return {"ticker": "TEST"}


class FailingHistory:
    """HistoryManager whose write path always fails, like a dropped connection."""

    def _save_candles_to_db(
        self, figi: str, ticker: str, timeframe: Timeframe, candles: list[Candle]
    ) -> None:
        raise OperationalError("INSERT INTO market_data", {}, Exception("server closed"))


def test_a_failed_chunk_reaches_the_caller_instead_of_looking_saved() -> None:
    broker = FakeBroker(hourly_candles(24))
    loader = CandleLoader(FailingHistory(), broker)  # type: ignore[arg-type]

    with pytest.raises(ChunkLoadError):
        loader.load_period(
            figi="FIGI",
            timeframe=Timeframe.H1,
            start_date=START,
            end_date=START + timedelta(days=1),
            verbose=False,
        )


def test_load_range_reports_the_failed_chunk() -> None:
    broker = FakeBroker(hourly_candles(24))
    loader = CandleLoader(FailingHistory(), broker)  # type: ignore[arg-type]

    stats = load_range(
        loader,
        figi="FIGI",
        ticker="TEST",
        start=START,
        end=START + timedelta(days=2),
        timeframe=Timeframe.H1,
    )

    assert not stats.ok
    assert "OperationalError" in stats.errors[0]
