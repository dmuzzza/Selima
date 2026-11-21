"""Candles of any timeframe from a fixed start date: fixed chunks, idempotent inserts.

The file name is historical (it started with daily series); the loader serves
every timeframe of `Timeframe`. The documented limits
(`sdk_t_bank_docs/services/quotes/faq_marketdata.md`) are three months and at most
2400 candles per request for `CANDLE_INTERVAL_HOUR` (700 for `CANDLE_INTERVAL_4_HOUR`),
and six years with the same 2400 cap for `CANDLE_INTERVAL_DAY`. So a daily series
starting in 2020 is requested in pieces of three years, and an hourly one in
pieces of 89 days: 89 * 24 = 2136 bars stays under the count cap, and 89 days
stays inside the three-month range.

Neighbouring pieces overlap by a few days: a boundary bar then arrives twice, and
the insert (`ON CONFLICT (figi, timeframe, open_time) DO UPDATE` in
`HistoryManager._save_candles_to_db`) keeps one row for it. The overlap rules out
a gap at the boundary, the conflict clause rules out a duplicate.

Loading is additive: a bar that is already stored is rewritten with the same
value from the same source, not appended a second time, so re-running the load
over an existing series neither duplicates rows nor shortens it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from src.market_data.timeframe import Timeframe

DEFAULT_CHUNK_DAYS = 1095  # three years: half of the documented six-year range
DEFAULT_OVERLAP_DAYS = 10  # a boundary bar must arrive in both neighbouring chunks

# Intraday requests are limited to three months, and 4h to 700 candles:
# 89 days gives 534 bars at 4h and 2136 at 1h, so both stay under the cap.
INTRADAY_CHUNK_DAYS = 89
INTRADAY_OVERLAP_DAYS = 3  # three days of overlap: 18 bars at 4h, 72 at 1h


def default_chunk_settings(timeframe: Timeframe) -> tuple[int, int]:
    """`(chunk_days, overlap_days)` for a timeframe, from the documented limits."""
    if timeframe in (Timeframe.D1, Timeframe.W1):
        return DEFAULT_CHUNK_DAYS, DEFAULT_OVERLAP_DAYS
    return INTRADAY_CHUNK_DAYS, INTRADAY_OVERLAP_DAYS


class PeriodLoader(Protocol):
    """The part of `CandleLoader` this module needs, so a fake can stand in."""

    def load_period(
        self,
        figi: str,
        timeframe: Timeframe,
        start_date: datetime,
        end_date: datetime,
        verbose: bool = ...,
    ) -> tuple[int, int]: ...


def plan_chunks(
    start: datetime,
    end: datetime,
    *,
    chunk_days: int = DEFAULT_CHUNK_DAYS,
    overlap_days: int = DEFAULT_OVERLAP_DAYS,
) -> list[tuple[datetime, datetime]]:
    """Consecutive `[start, end]` pieces that cover the range without a hole.

    Each next piece starts `overlap_days` before the previous one ended, so the
    bars on a boundary belong to both pieces. `end` of the last piece is the
    requested `end`, not a rounded date.
    """
    if chunk_days < 1:
        raise ValueError("chunk_days must be >= 1")
    if overlap_days < 0:
        raise ValueError("overlap_days must be >= 0")
    if overlap_days >= chunk_days:
        raise ValueError("overlap_days must be smaller than chunk_days")
    if end <= start:
        raise ValueError("end must be after start")

    span = timedelta(days=chunk_days)
    step = timedelta(days=chunk_days - overlap_days)

    chunks: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        chunk_end = min(cursor + span, end)
        chunks.append((cursor, chunk_end))
        if chunk_end >= end:
            break
        cursor += step
    return chunks


@dataclass(frozen=True)
class LoadStats:
    """What one ticker's load did: pieces, candles returned, failed pieces."""

    figi: str
    ticker: str
    chunks: int
    fetched: int
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return not self.errors

    def describe(self) -> dict:
        return {
            "figi": self.figi,
            "ticker": self.ticker,
            "chunks": self.chunks,
            "fetched": self.fetched,
            "errors": list(self.errors),
        }


def load_range(
    loader: PeriodLoader,
    *,
    figi: str,
    ticker: str,
    start: datetime,
    end: datetime,
    timeframe: Timeframe = Timeframe.D1,
    chunk_days: int | None = None,
    overlap_days: int | None = None,
) -> LoadStats:
    """Load candles piece by piece; one failed piece does not stop the rest.

    `fetched` counts candles returned by the API, overlap included, so it is
    normally larger than the number of stored rows. The stored count is read back
    from the database by the caller. Chunk and overlap default to the documented
    limits of the timeframe; a caller may override them for a special case.
    """
    default_chunk, default_overlap = default_chunk_settings(timeframe)
    chunks = plan_chunks(
        start,
        end,
        chunk_days=chunk_days if chunk_days is not None else default_chunk,
        overlap_days=overlap_days if overlap_days is not None else default_overlap,
    )
    fetched = 0
    errors: list[str] = []

    for index, (chunk_start, chunk_end) in enumerate(chunks, 1):
        try:
            loaded, _ = loader.load_period(
                figi=figi,
                timeframe=timeframe,
                start_date=chunk_start,
                end_date=chunk_end,
                verbose=False,
            )
        except Exception as exc:  # noqa: BLE001 - one piece must not stop the ticker
            errors.append(
                f"chunk {index} ({chunk_start.date()}..{chunk_end.date()}): "
                f"{type(exc).__name__}: {exc}"
            )
            continue
        fetched += loaded

    return LoadStats(
        figi=figi, ticker=ticker, chunks=len(chunks), fetched=fetched, errors=tuple(errors)
    )
