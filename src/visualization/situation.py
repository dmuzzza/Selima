"""Current-situation snapshot: body extrema and the levels they draw (ADR-042).

A different rule from `swings.py`: no zig-zag thinning and no indicator at all.
An extremum here is a bar whose *body* stands above (below) the bodies of
`window` bars on the left and `window` bars on the right, and the move to the
deepest body on each side reaches a threshold in percent.

Every extremum draws a horizontal line to the right. The line ends at the first
*decisive* crossing: the bar closes beyond the line by more than `break_pct`
percent of the line price, and the bar direction agrees with the crossing
(bullish up, bearish down). A wick that pokes through the level does not count.
The extremum bar itself is the root of the line, never a crossing.

The module is pure: no database, no network, no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from src.market_data.models import Candle
from src.visualization.patterns import SATURDAY
from src.visualization.swings import HIGH, LOW, body_high, body_low

UP = "up"
DOWN = "down"


MAJOR = "major"
MINOR = "minor"


@dataclass(frozen=True)
class BodyExtremum:
    """One confirmed turning point of the body series.

    `index` is the first bar of the flat top or bottom: a run of equal body
    values is one extremum, not a missed one (ADR-042).
    """

    index: int
    time: datetime
    price: float
    kind: str
    scale: str = MAJOR

    @property
    def is_high(self) -> bool:
        return self.kind == HIGH


@dataclass(frozen=True)
class Level:
    """A horizontal line drawn from an extremum up to its decisive crossing."""

    extremum: BodyExtremum
    break_index: int | None = None
    break_time: datetime | None = None
    break_price: float | None = None
    break_direction: str | None = None

    @property
    def alive(self) -> bool:
        """True while no bar has crossed the level decisively."""
        return self.break_index is None

    @property
    def price(self) -> float:
        return self.extremum.price

    @property
    def is_high(self) -> bool:
        return self.extremum.is_high

    @property
    def members(self) -> tuple[BodyExtremum, ...]:
        """The extrema this line rests on — one until levels are merged."""
        return (self.extremum,)


@dataclass(frozen=True)
class MergedLevel:
    """Several extrema of one kind merged into a single line (ADR-042).

    Two body highs 0.1% apart are the same resistance seen twice: separate lines
    at 2049 and 2051 read as a channel that does not exist. The line sits at the
    average of its points and its crossing is measured against that average,
    scanning only after the *last* point. A return to the level between the
    points is not a break, but a decisive crossing there closes the line and the
    next touch starts a new one (ADR-052).
    """

    price: float
    members: tuple[BodyExtremum, ...]
    break_index: int | None = None
    break_time: datetime | None = None
    break_price: float | None = None
    break_direction: str | None = None

    @property
    def alive(self) -> bool:
        """True while no bar has crossed the merged line decisively."""
        return self.break_index is None

    @property
    def is_high(self) -> bool:
        return self.members[0].is_high

    @property
    def kind(self) -> str:
        return self.members[0].kind

    @property
    def start_index(self) -> int:
        """Index of the first point: the left end of the line."""
        return self.members[0].index

    @property
    def start_time(self) -> datetime:
        return self.members[0].time

    @property
    def last_index(self) -> int:
        return self.members[-1].index


def _runs(values: Sequence[float]) -> list[tuple[int, int]]:
    """Inclusive index ranges of equal neighbouring values."""
    runs: list[tuple[int, int]] = []
    start = 0
    for index in range(1, len(values)):
        if values[index] != values[start]:
            runs.append((start, index - 1))
            start = index
    if values:
        runs.append((start, len(values) - 1))
    return runs


def is_flat_bar(candle: Candle) -> bool:
    """A bar with no range at all: `open == high == low == close`.

    The auction bar before the session (06:00 MSK on 1h, 03:00 on 4h) prints
    one price for the whole hour. Its body is a point, so it wins every body
    comparison around it and becomes a level nobody traded at (ADR-051).
    """
    return candle.open == candle.high == candle.low == candle.close


def is_anomalous_bar(candle: Candle) -> bool:
    """A bar that must not build a level: a weekend session or a flat auction bar.

    A weekend session is thin and its prints are noise: MGNT 1h 18.10.2026
    19:00 opened 6.3% below the market and closed back, which made a live
    support 5% under the price. A flat auction bar is the same story with no
    range at all (ADR-051). Candles are stored in MSK, so the weekday is the
    exchange weekday.

    `candle_source == 2` is deliberately not checked: on a weekday it marks the
    dealer session of a holiday (04.11.2026 03:00-09:00 and 19:00-23:00 MSK),
    which trades with a real volume. MGNT 1h 04.11 23:00 low 1761.0 is a touch
    of the 1759.5 / 1760.5 support, not noise (ADR-053).
    """
    return candle.open_time.weekday() >= SATURDAY or is_flat_bar(candle)


def trading_candles(candles: Sequence[Candle]) -> tuple[list[Candle], list[int]]:
    """The series without anomalous bars and the index of each kept bar.

    Extrema, levels and crossings are built on the compressed series, so an
    anomalous bar is neither an extremum nor a neighbour in the window nor a
    crossing. The map restores the original indexes for drawing.
    """
    kept: list[Candle] = []
    index_map: list[int] = []
    for index, candle in enumerate(candles):
        if is_anomalous_bar(candle):
            continue
        kept.append(candle)
        index_map.append(index)
    return kept, index_map


def restore_extrema(
    extrema: Sequence[BodyExtremum], index_map: Sequence[int]
) -> list[BodyExtremum]:
    """Map extrema found on the compressed series back to the original bars."""
    return [replace(item, index=index_map[item.index]) for item in extrema]


def restore_levels(
    levels: Sequence[MergedLevel], index_map: Sequence[int]
) -> list[MergedLevel]:
    """Map merged levels back to the original bars, keeping the crossing bar."""
    restored: list[MergedLevel] = []
    for level in levels:
        members = tuple(replace(item, index=index_map[item.index]) for item in level.members)
        break_index = None if level.break_index is None else index_map[level.break_index]
        restored.append(replace(level, members=members, break_index=break_index))
    return sorted(restored, key=lambda item: item.start_index)


def find_body_extrema(
    candles: Sequence[Candle],
    *,
    window: int = 15,
    min_move_pct: float = 1.5,
    scale: str = MAJOR,
) -> list[BodyExtremum]:
    """Body extrema that clear the move threshold on both sides.

    A *run* of equal body values counts as one extremum: a double top whose two
    bodies close at the same price is the most common real reversal, and a
    strict `>` comparison used to discard both bars. The run is compared with
    the `window` bars outside it, and its price is the shared body level.

    `window` bars are required on each side, so the first and the last `window`
    bars of the series can never be confirmed extrema. A run that is both a
    body high and a body low (an outside bar) is skipped: the turn has no
    direction.
    """
    if window < 1:
        raise ValueError(f"window must be >= 1, got {window}")
    if min_move_pct < 0:
        raise ValueError(f"min_move_pct must be >= 0, got {min_move_pct}")
    if scale not in (MAJOR, MINOR):
        raise ValueError(f"scale must be '{MAJOR}' or '{MINOR}', got {scale!r}")

    highs = [body_high(candle) for candle in candles]
    lows = [body_low(candle) for candle in candles]
    found: list[BodyExtremum] = []
    outside: list[tuple[int, float]] = []

    for is_high, values, depth in (
        (True, highs, lows),
        (False, lows, highs),
    ):
        for start, end in _runs(values):
            if start - window < 0 or end + 1 + window > len(values):
                continue
            value = values[start]
            left = slice(start - window, start)
            right = slice(end + 1, end + 1 + window)
            neighbours = values[left] + values[right]
            clear = (
                all(value > other for other in neighbours)
                if is_high
                else all(value < other for other in neighbours)
            )
            if not clear:
                continue
            # Depth on each side: the furthest opposing body, so a high is
            # measured down to the lowest body and a low up to the highest one.
            if is_high:
                depth_left = min(depth[left])
                depth_right = min(depth[right])
                move_left = (value - depth_left) / value * 100.0
                move_right = (value - depth_right) / value * 100.0
            else:
                depth_left = max(depth[left])
                depth_right = max(depth[right])
                move_left = (depth_left - value) / value * 100.0
                move_right = (depth_right - value) / value * 100.0
            if min(move_left, move_right) < min_move_pct:
                continue
            found.append(
                BodyExtremum(
                    index=start,
                    time=candles[start].open_time,
                    price=value,
                    kind=HIGH if is_high else LOW,
                    scale=scale,
                )
            )

    # A run that is a body high and a body low at once is an outside bar: the
    # body spans both windows, so the turn has no direction. Drop such pairs.
    high_runs = {(item.index, item.price) for item in found if item.is_high}
    low_runs = {(item.index, item.price) for item in found if not item.is_high}
    for high in sorted(high_runs):
        for low in sorted(low_runs):
            if high[0] == low[0]:
                outside.append(high)
                outside.append(low)
    return sorted(
        (item for item in found if (item.index, item.price) not in outside),
        key=lambda item: item.index,
    )


def _find_break(
    candles: Sequence[Candle],
    *,
    start_index: int,
    price: float,
    is_high: bool,
    break_pct: float,
) -> tuple[int, datetime, float, str] | None:
    """First decisive crossing of `price` strictly after `start_index`."""
    threshold = price * break_pct / 100.0
    for index in range(start_index + 1, len(candles)):
        candle = candles[index]
        bullish = candle.close > candle.open
        bearish = candle.close < candle.open
        if is_high:
            crossed = bullish and candle.close - price > threshold
            direction = UP
        else:
            crossed = bearish and price - candle.close > threshold
            direction = DOWN
        if crossed:
            return index, candle.open_time, candle.close, direction
    return None


def build_levels(
    candles: Sequence[Candle],
    extrema: Sequence[BodyExtremum],
    *,
    break_pct: float = 0.1,
) -> list[Level]:
    """Extend every extremum to the right until a decisive crossing.

    A resistance (from a body high) is crossed upwards by a bullish bar that
    closes more than `break_pct` percent above the level; a support (from a body
    low) is crossed downwards by a bearish bar that closes more than `break_pct`
    percent below it. Bars before the extremum are never scanned,
    so the root of the line cannot break itself.
    """
    if break_pct < 0:
        raise ValueError(f"break_pct must be >= 0, got {break_pct}")

    levels: list[Level] = []
    for extremum in extrema:
        found = _find_break(
            candles,
            start_index=extremum.index,
            price=extremum.price,
            is_high=extremum.is_high,
            break_pct=break_pct,
        )
        if found is None:
            levels.append(Level(extremum=extremum))
            continue
        index, time, close, direction = found
        levels.append(
            Level(
                extremum=extremum,
                break_index=index,
                break_time=time,
                break_price=close,
                break_direction=direction,
            )
        )
    return levels


def _band_span(prices: Sequence[float]) -> float:
    """Width of a price band as a percent of its mean: `(max - min) / mean * 100`."""
    mean = sum(prices) / len(prices)
    return (max(prices) - min(prices)) / mean * 100.0 if mean else 0.0


def _group_time_ordered(
    levels: Sequence[Level],
    *,
    tolerance_pct: float,
    max_span_bars: int,
    candles: Sequence[Candle] | None = None,
    break_pct: float = 0.1,
) -> list[list[Level]]:
    """Same-kind levels grouped by price band, then split by time and crossing.

    Points are first collected into one price band `(max - min) / mean * 100 <=
    tolerance_pct`. Inside a band they are walked oldest first: the group ends
    when a point sits more than `max_span_bars` bars after the group's first
    point, or when the line was crossed decisively between the last point of
    the group and the next point (ADR-052). A return to the level without a
    crossing keeps the group together.

    The band is checked before time, so a near point of another band no longer
    breaks the chain: MGNT 1h low 1759.5 (27.10 09:00) and 1760.5 (03.11 13:00)
    are 0.06% and 137 bars apart, but a 1779 low in between split them when
    points were walked strictly by time (ADR-053).
    """
    groups: list[list[Level]] = []
    for kind in (HIGH, LOW):
        items = sorted(
            (level for level in levels if level.extremum.kind == kind),
            key=lambda level: (level.price, level.extremum.index),
        )
        bands: list[list[Level]] = []
        band: list[Level] = []
        for item in items:
            if band and _band_span([level.price for level in band] + [item.price]) > tolerance_pct:
                bands.append(band)
                band = []
            band.append(item)
        if band:
            bands.append(band)
        for members in bands:
            ordered = sorted(members, key=lambda level: level.extremum.index)
            current: list[Level] = []
            for item in ordered:
                if current:
                    prices = [level.price for level in current] + [item.price]
                    too_wide = _band_span(prices) > tolerance_pct
                    too_long = item.extremum.index - current[0].extremum.index > max_span_bars
                    crossed = False
                    if not too_wide and not too_long and candles is not None:
                        price = sum(level.price for level in current) / len(current)
                        found = _find_break(
                            candles,
                            start_index=current[-1].extremum.index,
                            price=price,
                            is_high=current[0].is_high,
                            break_pct=break_pct,
                        )
                        crossed = found is not None and found[0] <= item.extremum.index
                    if too_wide or too_long or crossed:
                        groups.append(current)
                        current = []
                current.append(item)
            if current:
                groups.append(current)
    return sorted(groups, key=lambda group: min(level.extremum.index for level in group))


def group_levels(
    levels: Sequence[Level],
    *,
    tolerance_pct: float = 0.4,
    max_span_bars: int = 150,
) -> list[list[Level]]:
    """Group same-kind levels in time order inside one `tolerance_pct` band.

    The band is measured as `(max - min) / mean * 100` over the group, so a long
    chain of near prices cannot drift wider than the tolerance. Highs and lows
    are never grouped together: a resistance and a support a tick apart are two
    different lines.

    Points must also be close in time: a group is closed when a member sits more
    than `max_span_bars` bars after the group's first point. Without that limit
    the price band alone merged touches a year apart — GAZP 1d high 130.89 on
    30.08.2024 and 130.53 on 18.12.2025 became one line that ran 462 bars and
    was crossed 51 times, which is a coincidence of prices, not a level.

    Without candles a crossing cannot be checked; `merge_levels` does it.
    """
    if tolerance_pct < 0:
        raise ValueError(f"tolerance_pct must be >= 0, got {tolerance_pct}")
    if max_span_bars < 0:
        raise ValueError(f"max_span_bars must be >= 0, got {max_span_bars}")
    return _group_time_ordered(
        levels, tolerance_pct=tolerance_pct, max_span_bars=max_span_bars
    )


def merge_levels(
    candles: Sequence[Candle],
    levels: Sequence[Level],
    *,
    tolerance_pct: float = 0.4,
    break_pct: float = 0.1,
    max_span_bars: int = 150,
) -> list[MergedLevel]:
    """Collapse near levels into one line at their average price.

    A single-member group reproduces its `Level` exactly: same price, same
    crossing. The result is sorted by the left end of the line.

    A decisive crossing between two points closes the line: the group is split
    there and the next touch starts a new line (ADR-052). The crossing of a
    line is measured against the group's average price from its last point.
    """
    merged: list[MergedLevel] = []
    for group in _group_time_ordered(
        levels,
        tolerance_pct=tolerance_pct,
        max_span_bars=max_span_bars,
        candles=candles,
        break_pct=break_pct,
    ):
        members = tuple(sorted((level.extremum for level in group), key=lambda item: item.index))
        price = sum(item.price for item in members) / len(members)
        found = _find_break(
            candles,
            start_index=members[-1].index,
            price=price,
            is_high=members[0].is_high,
            break_pct=break_pct,
        )
        if found is None:
            merged.append(MergedLevel(price=price, members=members))
            continue
        index, time, close, direction = found
        merged.append(
            MergedLevel(
                price=price,
                members=members,
                break_index=index,
                break_time=time,
                break_price=close,
                break_direction=direction,
            )
        )
    return sorted(merged, key=lambda level: level.start_index)


def summarize(levels: Sequence[Level | MergedLevel]) -> dict[str, int]:
    """Counts for the page header.

    `levels` counts lines, `points` counts the extrema behind them: after a
    merge the two differ, and both numbers are worth showing.
    """
    alive = sum(1 for level in levels if level.alive)
    highs = sum(1 for level in levels if level.is_high)
    points = sum(len(level.members) for level in levels)
    return {
        "levels": len(levels),
        "points": points,
        "alive": alive,
        "broken": len(levels) - alive,
        "highs": highs,
        "lows": len(levels) - highs,
    }
