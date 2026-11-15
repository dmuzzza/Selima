"""Chunked daily loading: coverage of a boundary, idempotent inserts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.market_data.candle_loader import CandleLoader
from src.market_data.daily_load import load_daily_range, plan_chunks
from src.market_data.models import Candle
from src.market_data.timeframe import Timeframe

START = datetime(2020, 1, 1, tzinfo=UTC)


def daily_candles(count: int, start: datetime = START) -> list[Candle]:
    candles: list[Candle] = []
    for index in range(count):
        price = 100.0 + index * 0.01
        candles.append(
            Candle(
                open_time=start + timedelta(days=index),
                open=price,
                high=price,
                low=price,
                close=price,
                volume=1000,
            )
        )
    return candles


class FakeBroker:
    """Returns the bars that fall inside the requested range, like the API does."""

    def __init__(self, candles: list[Candle]) -> None:
        self.candles = candles
        self.requests: list[tuple[datetime, datetime]] = []

    def get_candles(
        self, figi: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Candle]:
        self.requests.append((start, end))
        return [candle for candle in self.candles if start <= candle.open_time <= end]

    def get_instrument_by_figi(self, figi: str) -> dict[str, str]:
        return {"ticker": "TEST"}


class FakeHistory:
    """Stands in for HistoryManager: one row per (figi, timeframe, open_time)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, datetime], Candle] = {}
        self.writes = 0

    def _save_candles_to_db(
        self, figi: str, ticker: str, timeframe: Timeframe, candles: list[Candle]
    ) -> None:
        self.writes += 1
        for candle in candles:
            self.rows[(figi, timeframe.value, candle.open_time)] = candle


def test_plan_chunks_covers_the_range_without_a_hole() -> None:
    end = START + timedelta(days=1000)
    chunks = plan_chunks(START, end, chunk_days=365, overlap_days=10)

    assert chunks[0][0] == START
    assert chunks[-1][1] == end
    for (_, previous_end), (next_start, _) in zip(chunks, chunks[1:], strict=False):
        # The next piece starts inside the previous one: a boundary bar is
        # requested twice instead of falling between the two requests.
        assert next_start < previous_end


def test_plan_chunks_rejects_impossible_settings() -> None:
    with pytest.raises(ValueError):
        plan_chunks(START, START, chunk_days=365)
    with pytest.raises(ValueError):
        plan_chunks(START, START + timedelta(days=10), chunk_days=365, overlap_days=365)
    with pytest.raises(ValueError):
        plan_chunks(START, START + timedelta(days=10), chunk_days=0)


def test_load_fills_the_series_across_chunk_boundaries() -> None:
    candles = daily_candles(1200)
    broker = FakeBroker(candles)
    history = FakeHistory()

    stats = load_daily_range(
        CandleLoader(history, broker),  # type: ignore[arg-type]
        figi="FIGI",
        ticker="TEST",
        start=START,
        end=START + timedelta(days=1200),
        chunk_days=365,
        overlap_days=10,
    )

    assert stats.ok
    assert stats.chunks == 4
    # Boundary bars arrive in two requests, the upsert keeps one row for them.
    assert stats.fetched > len(candles)
    assert len(history.rows) == len(candles)

    stored = sorted(history.rows.values(), key=lambda candle: candle.open_time)
    assert stored[0].open_time == START
    assert stored[-1].open_time == START + timedelta(days=1199)
    steps = {
        (later.open_time - earlier.open_time).days
        for earlier, later in zip(stored, stored[1:], strict=False)
    }
    assert steps == {1}


def test_second_run_does_not_duplicate_rows() -> None:
    candles = daily_candles(1200)
    broker = FakeBroker(candles)
    history = FakeHistory()
    loader = CandleLoader(history, broker)  # type: ignore[arg-type]

    first = load_daily_range(
        loader,
        figi="FIGI",
        ticker="TEST",
        start=START,
        end=START + timedelta(days=1200),
        chunk_days=365,
        overlap_days=10,
    )
    rows_after_first = dict(history.rows)
    second = load_daily_range(
        loader,
        figi="FIGI",
        ticker="TEST",
        start=START,
        end=START + timedelta(days=1200),
        chunk_days=365,
        overlap_days=10,
    )

    assert first.fetched == second.fetched
    assert history.rows.keys() == rows_after_first.keys()
    assert len(history.rows) == len(candles)


def test_additive_load_keeps_bars_before_the_new_start() -> None:
    """A series that already starts earlier must not lose its oldest bars."""
    candles = daily_candles(1200)
    broker = FakeBroker(candles)
    history = FakeHistory()
    loader = CandleLoader(history, broker)  # type: ignore[arg-type]

    load_daily_range(
        loader,
        figi="FIGI",
        ticker="TEST",
        start=START,
        end=START + timedelta(days=1200),
        chunk_days=365,
        overlap_days=10,
    )
    # A later request for a shorter, more recent range: nothing is deleted.
    load_daily_range(
        loader,
        figi="FIGI",
        ticker="TEST",
        start=START + timedelta(days=900),
        end=START + timedelta(days=1200),
        chunk_days=365,
        overlap_days=10,
    )

    assert len(history.rows) == len(candles)
    assert min(row.open_time for row in history.rows.values()) == START
