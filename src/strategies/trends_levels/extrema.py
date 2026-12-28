"""Causal body extrema: the one place a turning point becomes known (ADR-064).

The rule itself is `find_body_extrema` (`src/visualization/situation.py`): a body
high or low that clears `min_move_pct` against the `window` bars on both sides,
anomalous bars excluded (ADR-051, ADR-053). What this module adds is *when* the
extremum is known: the right window closes only on the `window`-th bar after the
flat run ends, so `confirmed_index = run_end + window` in original bar indexes.

The strategy and the page read the same function: a bar may use only extrema
whose `confirmed_index` is not after it. An extremum whose confirmation lies
beyond the last bar of the series is dropped — it is not known yet.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from src.market_data.models import Candle
from src.visualization.patterns import SATURDAY
from src.visualization.situation import (
    MAJOR,
    BodyExtremum,
    find_body_extrema,
    trading_candles,
)
from src.visualization.swings import HIGH, body_high, body_low


def is_weekend_bar(candle: Candle) -> bool:
    """A weekend session bar: weekday >= 5 in the stored MSK time (ADR-031)."""
    return candle.open_time.weekday() >= SATURDAY


def without_weekend(candles: Sequence[Candle]) -> tuple[list[Candle], list[int]]:
    """The series without weekend bars and the original index of each kept bar.

    Weekend sessions are thin and their prints are noise for this model: the
    bars are removed from the series itself, so they are neither drawn nor
    counted in any window (ADR-064). `index_map` restores original indexes.
    """
    kept: list[Candle] = []
    index_map: list[int] = []
    for index, candle in enumerate(candles):
        if is_weekend_bar(candle):
            continue
        kept.append(candle)
        index_map.append(index)
    return kept, index_map


@dataclass(frozen=True)
class CausalExtremum:
    """A body extremum with the bar that makes it known."""

    index: int
    confirmed_index: int
    time: datetime
    price: float
    kind: str
    scale: str = MAJOR

    @property
    def is_high(self) -> bool:
        return self.kind == HIGH

    def known_at(self, bar: int) -> bool:
        """True when the extremum was already confirmed on `bar`."""
        return self.confirmed_index <= bar


def _run_end(extremum: BodyExtremum, values: Sequence[float]) -> int:
    """Last bar of the flat run the extremum starts on (ADR-042)."""
    end = extremum.index
    while end + 1 < len(values) and values[end + 1] == extremum.price:
        end += 1
    return end


def find_causal_extrema(
    candles: Sequence[Candle],
    *,
    window: int = 15,
    min_move_pct: float = 1.5,
    scale: str = MAJOR,
) -> list[CausalExtremum]:
    """Body extrema confirmed within the series, each with its confirmation bar.

    `window` bars are needed after the run, so the last `window` trading bars can
    never confirm an extremum. The result is prefix-invariant: cutting the series
    only removes the extrema whose confirmation bar is gone.
    """
    if window < 1:
        raise ValueError(f"window must be >= 1, got {window}")
    trading, index_map = trading_candles(candles)
    if len(trading) < 2 * window + 1:
        return []
    found = find_body_extrema(trading, window=window, min_move_pct=min_move_pct, scale=scale)
    highs = [body_high(candle) for candle in trading]
    lows = [body_low(candle) for candle in trading]
    result: list[CausalExtremum] = []
    for extremum in found:
        values = highs if extremum.is_high else lows
        confirm_trading = _run_end(extremum, values) + window
        if confirm_trading >= len(trading):
            continue
        result.append(
            CausalExtremum(
                index=index_map[extremum.index],
                confirmed_index=index_map[confirm_trading],
                time=extremum.time,
                price=extremum.price,
                kind=extremum.kind,
                scale=extremum.scale,
            )
        )
    return sorted(result, key=lambda item: item.index)
