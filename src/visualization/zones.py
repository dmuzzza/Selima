"""Consolidation zones: a band the price tested from both sides (ADR-043).

A zone is a pair of body extrema — a resistance and a support — that the price
respected for a while:

- the band between them is narrower than `max_width_pct`;
- the zone is at least `min_bars` long;
- each edge is touched at least `min_touches` times by a body;
- both edges are tested comparably often (`balance`), so a trend with one
  pullback is not reported as a box;
- the zone ends at the first decisive crossing of either edge, using the same
  rule as `situation.build_levels` (close beyond the line by `break_pct` and the
  bar direction agrees).

The module is pure: no database, no network, no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from src.market_data.models import Candle
from src.visualization.situation import BodyExtremum

UP = "up"
DOWN = "down"
ALIVE = "alive"


@dataclass(frozen=True)
class ConsolidationZone:
    """One band between a body high and a body low."""

    start: int
    end: int
    top: float
    bottom: float
    top_ext: BodyExtremum
    bottom_ext: BodyExtremum
    touches_top: int
    touches_bottom: int
    broken: str = ALIVE
    break_time: datetime | None = None

    @property
    def width_pct(self) -> float:
        return (self.top - self.bottom) / self.top * 100.0

    @property
    def bars(self) -> int:
        return self.end - self.start + 1

    @property
    def alive(self) -> bool:
        return self.broken == ALIVE

    @property
    def touches(self) -> int:
        """The weaker edge decides how well the band was tested."""
        return min(self.touches_top, self.touches_bottom)


def _first_break(
    candles: Sequence[Candle],
    top: float,
    bottom: float,
    after: int,
    break_pct: float,
) -> tuple[int, str] | None:
    """First decisive crossing of either edge, strictly after `after`."""
    up_threshold = top * break_pct / 100.0
    down_threshold = bottom * break_pct / 100.0
    for index in range(after + 1, len(candles)):
        candle = candles[index]
        if candle.close > candle.open and candle.close - top > up_threshold:
            return index, UP
        if candle.close < candle.open and bottom - candle.close > down_threshold:
            return index, DOWN
    return None


def find_zones(
    candles: Sequence[Candle],
    extrema: Sequence[BodyExtremum],
    *,
    break_pct: float = 0.1,
    max_width_pct: float = 7.0,
    min_bars: int = 12,
    min_touches: int = 3,
    balance: float = 0.4,
    touch_pct: float = 0.3,
    max_gap: int = 60,
) -> list[ConsolidationZone]:
    """Every band that satisfies the rules, before de-duplication.

    `max_gap` is how far apart the two extrema that form the edges may sit: a
    support found a year before the resistance is not the same box.

    Raises:
        ValueError: a negative threshold or a `balance` outside (0, 1].
    """
    if break_pct < 0:
        raise ValueError(f"break_pct must be >= 0, got {break_pct}")
    if max_width_pct <= 0:
        raise ValueError(f"max_width_pct must be > 0, got {max_width_pct}")
    if min_bars < 1:
        raise ValueError(f"min_bars must be >= 1, got {min_bars}")
    if min_touches < 1:
        raise ValueError(f"min_touches must be >= 1, got {min_touches}")
    if not 0 < balance <= 1:
        raise ValueError(f"balance must be in (0, 1], got {balance}")
    if touch_pct < 0:
        raise ValueError(f"touch_pct must be >= 0, got {touch_pct}")

    highs = [item for item in extrema if item.is_high]
    lows = [item for item in extrema if not item.is_high]
    zones: list[ConsolidationZone] = []

    for top in highs:
        for bottom in lows:
            if top.price <= bottom.price:
                continue
            if (top.price - bottom.price) / top.price * 100.0 > max_width_pct:
                continue
            if abs(top.index - bottom.index) > max_gap:
                continue

            start = min(top.index, bottom.index)
            both_formed = max(top.index, bottom.index)
            found = _first_break(candles, top.price, bottom.price, both_formed, break_pct)
            end = found[0] if found else len(candles) - 1
            if end - start + 1 < min_bars:
                continue

            top_touch = top.price * (1.0 - touch_pct / 100.0)
            bottom_touch = bottom.price * (1.0 + touch_pct / 100.0)
            touches_top = touches_bottom = 0
            for index in range(start, end + 1):
                candle = candles[index]
                if max(candle.open, candle.close) >= top_touch:
                    touches_top += 1
                if min(candle.open, candle.close) <= bottom_touch:
                    touches_bottom += 1
            if touches_top < min_touches or touches_bottom < min_touches:
                continue
            if min(touches_top, touches_bottom) / max(touches_top, touches_bottom) < balance:
                continue

            zones.append(
                ConsolidationZone(
                    start=start,
                    end=end,
                    top=top.price,
                    bottom=bottom.price,
                    top_ext=top,
                    bottom_ext=bottom,
                    touches_top=touches_top,
                    touches_bottom=touches_bottom,
                    broken=found[1] if found else ALIVE,
                    break_time=candles[end].open_time if found else None,
                )
            )
    return zones


def dedupe(
    zones: Sequence[ConsolidationZone],
    *,
    tol_pct: float = 0.4,
    min_overlap: float = 0.5,
) -> list[ConsolidationZone]:
    """Drop zones with the same band that also cover the same stretch of time.

    Near-identical body extrema (2049 and 2051) build the same box twice, and a
    shifted copy of the same band appears whenever one edge is found a few bars
    earlier. `min_overlap` is the share of the *shorter* zone that must lie
    inside the longer one; a band that only touches its neighbour is kept.
    The longer span wins: the list is sorted by length.
    """
    if tol_pct < 0:
        raise ValueError(f"tol_pct must be >= 0, got {tol_pct}")
    if not 0 < min_overlap <= 1:
        raise ValueError(f"min_overlap must be in (0, 1], got {min_overlap}")

    accepted: list[ConsolidationZone] = []
    for zone in sorted(zones, key=lambda item: -item.bars):
        duplicate = False
        for kept in accepted:
            same_top = abs(zone.top - kept.top) / kept.top * 100.0 <= tol_pct
            same_bottom = abs(zone.bottom - kept.bottom) / kept.bottom * 100.0 <= tol_pct
            common = min(zone.end, kept.end) - max(zone.start, kept.start) + 1
            covers = common > 0 and common >= min_overlap * min(zone.bars, kept.bars)
            if same_top and same_bottom and covers:
                duplicate = True
                break
        if not duplicate:
            accepted.append(zone)
    return sorted(accepted, key=lambda item: item.start)


def prune(
    zones: Sequence[ConsolidationZone],
    *,
    overlap: float = 0.8,
) -> list[ConsolidationZone]:
    """Longest first; drop a zone that mostly repeats an accepted one.

    `overlap` is the share of a zone's own bars that may lie inside a longer
    accepted zone. 0.8 keeps a shorter box that merely follows a longer one:
    MGNT 1h reports 03.11–05.11 (3.1%) and 10.11–19.11 (5.3%) as two zones, and
    they must both survive.
    """
    if not 0 < overlap <= 1:
        raise ValueError(f"overlap must be in (0, 1], got {overlap}")

    accepted: list[ConsolidationZone] = []
    for zone in sorted(zones, key=lambda item: (-item.bars, item.width_pct)):
        clash = False
        for kept in accepted:
            common = min(zone.end, kept.end) - max(zone.start, kept.start) + 1
            if common > 0 and common >= overlap * zone.bars:
                clash = True
                break
        if not clash:
            accepted.append(zone)
    return sorted(accepted, key=lambda item: item.start)


def select_zones(
    candles: Sequence[Candle],
    extrema: Sequence[BodyExtremum],
    **kwargs: Any,
) -> list[ConsolidationZone]:
    """`find_zones` followed by `dedupe` and `prune` — the page's list."""
    return prune(dedupe(find_zones(candles, extrema, **kwargs)))


def summarize(zones: Sequence[ConsolidationZone]) -> dict[str, int]:
    """Counts for the page header."""
    return {
        "zones": len(zones),
        "zones_alive": sum(1 for zone in zones if zone.alive),
        "zones_broken": sum(1 for zone in zones if not zone.alive),
    }
