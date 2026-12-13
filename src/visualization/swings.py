"""Swing highs and lows built on candle bodies, for visual hypothesis work.

The rule is deliberately simple and has no look-ahead beyond `right` bars:

- only the body matters: ``body_high = max(open, close)``, ``body_low = min(open, close)``;
  wicks never take part in the comparison;
- a bar is a pivot high when its body high is strictly above the body highs of
  `left` bars before and `right` bars after it; a pivot low is the mirror case;
- a bar that is both (a body outside bar) is not a pivot: the direction is
  ambiguous;
- pivots are then thinned by a zig-zag rule: a swing of the opposite kind is
  accepted only when the move from the previous swing is at least
  `min_move_pct` percent. A swing of the same kind replaces the previous one
  when it is more extreme, so a run of higher highs stays one swing.

Confirmation costs `right` bars: a pivot is known only after they close, and the
last swing is always ``provisional`` (nothing to the right has confirmed it yet).
Both facts matter when these swings become an entry rule: trading the bar of the
swing itself would be look-ahead (ADR-041).

The module is pure: no database, no network, no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from src.market_data.models import Candle

HIGH = "high"
LOW = "low"


@dataclass(frozen=True)
class Swing:
    """One confirmed (or provisional) turning point of the body series."""

    index: int
    time: datetime
    price: float
    kind: str
    provisional: bool = False

    @property
    def is_high(self) -> bool:
        return self.kind == HIGH


def body_high(candle: Candle) -> float:
    """Top of the candle body; the upper wick is ignored on purpose."""
    return max(candle.open, candle.close)


def body_low(candle: Candle) -> float:
    """Bottom of the candle body; the lower wick is ignored on purpose."""
    return min(candle.open, candle.close)


def pivot_candidates(
    candles: Sequence[Candle], *, left: int = 3, right: int = 3
) -> list[Swing]:
    """Raw body pivots in chronological order, without the zig-zag thinning."""
    if left < 1 or right < 1:
        raise ValueError(f"left and right must be >= 1, got {left} and {right}")

    highs = [body_high(candle) for candle in candles]
    lows = [body_low(candle) for candle in candles]
    found: list[Swing] = []
    for index in range(left, len(candles) - right):
        neighbours_high = highs[index - left : index] + highs[index + 1 : index + right + 1]
        neighbours_low = lows[index - left : index] + lows[index + 1 : index + right + 1]
        is_high = all(highs[index] > value for value in neighbours_high)
        is_low = all(lows[index] < value for value in neighbours_low)
        if is_high and is_low:
            # A body outside bar: the body spans both windows, so the turn has
            # no direction and cannot be used as an extreme.
            continue
        if is_high:
            found.append(
                Swing(
                    index=index,
                    time=candles[index].open_time,
                    price=highs[index],
                    kind=HIGH,
                )
            )
        elif is_low:
            found.append(
                Swing(
                    index=index,
                    time=candles[index].open_time,
                    price=lows[index],
                    kind=LOW,
                )
            )
    return found


def filter_swings(
    candidates: Sequence[Swing], *, min_move_pct: float = 1.0
) -> list[Swing]:
    """Zig-zag thinning: drop turns whose move is smaller than `min_move_pct`.

    A candidate of the same kind as the last swing replaces it when it is more
    extreme (higher high, lower low). The last kept swing is marked
    ``provisional``: the series may still extend it.
    """
    if min_move_pct < 0:
        raise ValueError(f"min_move_pct must be >= 0, got {min_move_pct}")

    swings: list[Swing] = []
    for candidate in candidates:
        if not swings:
            swings.append(candidate)
            continue
        last = swings[-1]
        if candidate.kind == last.kind:
            more_extreme = (
                candidate.price > last.price
                if last.is_high
                else candidate.price < last.price
            )
            if more_extreme:
                swings[-1] = candidate
            continue
        move_pct = abs(candidate.price - last.price) / last.price * 100.0
        if move_pct < min_move_pct:
            continue
        swings.append(candidate)

    if swings:
        swings[-1] = replace(swings[-1], provisional=True)
    return swings


def find_swings(
    candles: Sequence[Candle],
    *,
    left: int = 3,
    right: int = 3,
    min_move_pct: float = 1.0,
) -> list[Swing]:
    """Body pivots thinned by the zig-zag rule; the entry point of this module."""
    return filter_swings(
        pivot_candidates(candles, left=left, right=right),
        min_move_pct=min_move_pct,
    )
