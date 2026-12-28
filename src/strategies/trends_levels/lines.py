"""Trend lines between confirmed body extrema (ADR-065).

The first draft of the model: a line joins two extrema of the same kind
(high-high, low-low, minor extrema are not used). Two points make the solid
part: the start and the end; after the second point the line continues in the
same direction as a dashed extension until it is broken.

The angle is measured from the data, never from the screen: a zoom must not
change whether a line is valid. `slope_pct_per_bar` is the price change between
the points in percent of the first price per bar, and the angle is
`atan(|slope| / scale)` with one fixed scale — `angle_scale_pct_per_bar` percent
per bar is 45 degrees (0.05 %/bar by default, the median of the shipped
slices). The angle is 20..80 degrees: a flat line is noise, a near-vertical one
is a gap, not a trend.

Direction: a line of highs (red) goes only down, a line of lows (green) only up.
A pair against the direction is not a trend line at all.

Break: a line is broken by a candle of the opposite colour closing beyond it.
A line of lows (green) is broken by a red candle closing below it; a line of
highs (red) is broken by a green candle closing above it. Wicks and candles of
the same colour do not break the line. Every bar strictly between the two
points is checked first: the first break there drops the pair, because the line
was already broken before its second point.

Extension: after the second point the line keeps its direction as a dashed
line until the break bar. `TrendLine.end_index` is the break bar, or the last
bar of the series when the line is still alive; `broken` tells the two apart.

One extension per second point: several first points may reach the same second
extremum, and drawing a fan of dashed lines from it is noise. `merge_extensions`
groups the valid pairs by their second point and builds one `LineExtension`
with the mean slope of the group (price per bar). The group is known as a whole
from the confirmation of that second point, so the merge is causal; the break
of the merged line is found again by the same `candle_breaks` rule. An
extension whose mean angle falls outside `[min_angle_deg, max_angle_deg]` is
dropped.

Causality: the second extremum is confirmed `window` bars after it, so the line
exists from `second.confirmed_index` on (`TrendLine.known_at`). All bars the
interior check reads lie strictly before that confirmation; the extension is
known only up to the current bar (`TrendLine.extension_end_at`), so a prefix
cannot change a line that is already known. The page draws the dashed part
only up to the right edge of the view, and a strategy must not look past it.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from src.market_data.models import Candle
from src.visualization.swings import HIGH, LOW

from .extrema import CausalExtremum

DEFAULT_MIN_ANGLE_DEG = 20.0
DEFAULT_MAX_ANGLE_DEG = 80.0
DEFAULT_ANGLE_SCALE_PCT_PER_BAR = 0.05


@dataclass(frozen=True)
class TrendLine:
    """Two confirmed extrema of one kind and the dashed extension after them."""

    first: CausalExtremum
    second: CausalExtremum
    kind: str
    angle_deg: float
    slope_pct_per_bar: float
    end_index: int
    broken: bool = False

    @property
    def slope_price_per_bar(self) -> float:
        """Slope in price units per bar: how the extension is drawn."""
        return (self.second.price - self.first.price) / (
            self.second.index - self.first.index
        )

    @property
    def confirmed_index(self) -> int:
        """The bar that makes the line known: the confirmation of its end."""
        return self.second.confirmed_index

    def known_at(self, bar: int) -> bool:
        """True when the line already existed on `bar`."""
        return self.confirmed_index <= bar

    def extension_end_at(self, bar: int) -> int:
        """The last bar of the dashed extension that is known on `bar`.

        The extension is not known in the future: on bar `t` it reaches `t` at
        most, even when the break is found later in the series.
        """
        return min(self.end_index, bar)


@dataclass(frozen=True)
class LineExtension:
    """The single dashed continuation that leaves a second extremum.

    Several valid pairs may end at the same extremum; they are merged into one
    line with the mean slope of the group (price per bar).
    """

    second: CausalExtremum
    kind: str
    angle_deg: float
    slope_price_per_bar: float
    end_index: int
    broken: bool = False
    sources: int = 1

    @property
    def confirmed_index(self) -> int:
        """The bar that makes the extension known: the second point's bar."""
        return self.second.confirmed_index

    def known_at(self, bar: int) -> bool:
        return self.confirmed_index <= bar

    def extension_end_at(self, bar: int) -> int:
        """The last bar of the extension that is known on `bar`."""
        return min(self.end_index, bar)

    def price_at(self, index: int) -> float:
        return self.second.price + self.slope_price_per_bar * (
            index - self.second.index
        )


def line_angle_deg(
    first: CausalExtremum,
    second: CausalExtremum,
    *,
    scale_pct_per_bar: float = DEFAULT_ANGLE_SCALE_PCT_PER_BAR,
) -> tuple[float, float]:
    """Angle in degrees and the slope in percent of the first price per bar.

    The angle depends only on the points and the fixed scale: the screen size
    and the zoom do not enter it.
    """
    if scale_pct_per_bar <= 0:
        raise ValueError(f"scale_pct_per_bar must be positive, got {scale_pct_per_bar}")
    bars = second.index - first.index
    if bars <= 0:
        raise ValueError(
            f"a line needs two bars in time order: {first.index} -> {second.index}"
        )
    if first.price <= 0:
        raise ValueError(f"price must be positive, got {first.price}")
    slope = (second.price - first.price) / first.price * 100.0 / bars
    angle = math.degrees(math.atan(abs(slope) / scale_pct_per_bar))
    return angle, slope


def line_price_at(first: CausalExtremum, second: CausalExtremum, index: int) -> float:
    """The price of the line at `index` (linear between the two points)."""
    span = second.index - first.index
    if span <= 0:
        raise ValueError(
            f"a line needs two bars in time order: {first.index} -> {second.index}"
        )
    share = (index - first.index) / span
    return first.price + (second.price - first.price) * share


def is_with_direction(first: CausalExtremum, second: CausalExtremum) -> bool:
    """A line of highs goes only down, a line of lows only up (ADR-065)."""
    if first.kind == HIGH:
        return second.price < first.price
    if first.kind == LOW:
        return second.price > first.price
    raise ValueError(f"unknown extremum kind: {first.kind!r}")


def candle_breaks(candle: Candle, price: float, kind: str) -> bool:
    """True when the candle breaks the line: opposite colour, close beyond it.

    A line of highs (red) is broken by a green candle closing above it; a line
    of lows (green) is broken by a red candle closing below it. A wick through
    the line or a candle of the same colour does not break it.
    """
    if kind == HIGH:
        return candle.close > candle.open and candle.close > price
    if kind == LOW:
        return candle.close < candle.open and candle.close < price
    raise ValueError(f"unknown extremum kind: {kind!r}")


def first_body_break(
    candles: Sequence[Candle], first: CausalExtremum, second: CausalExtremum
) -> int | None:
    """The first interior bar that breaks the line, or None.

    Only bars strictly between the two points are checked: a line broken there
    is not built at all.
    """
    if first.kind != second.kind:
        raise ValueError(
            f"a line joins one kind only: {first.kind!r} and {second.kind!r}"
        )
    for index in range(first.index + 1, second.index):
        if index < 0 or index >= len(candles):
            raise ValueError(
                f"bar {index} is outside the series of {len(candles)} candles"
            )
        price = line_price_at(first, second, index)
        if candle_breaks(candles[index], price, first.kind):
            return index
    return None


def first_break_from(
    candles: Sequence[Candle],
    second: CausalExtremum,
    slope_price_per_bar: float,
    kind: str,
) -> int | None:
    """The first bar after `second` that breaks a line of the given slope."""
    for index in range(second.index + 1, len(candles)):
        price = second.price + slope_price_per_bar * (index - second.index)
        if candle_breaks(candles[index], price, kind):
            return index
    return None


def merge_extensions(
    lines: Sequence[TrendLine],
    candles: Sequence[Candle],
    *,
    min_angle_deg: float = DEFAULT_MIN_ANGLE_DEG,
    max_angle_deg: float = DEFAULT_MAX_ANGLE_DEG,
    scale_pct_per_bar: float = DEFAULT_ANGLE_SCALE_PCT_PER_BAR,
) -> list[LineExtension]:
    """One dashed extension per second extremum, the mean of its pairs.

    A fan of dashed lines from one point is noise: the valid pairs that share
    the second extremum are averaged into one line (mean slope, price per bar).
    The group is known as a whole from `second.confirmed_index`, so the merge
    is causal. The break of the merged line is found again by `candle_breaks`;
    an extension whose mean angle falls outside the angle bounds is dropped.
    """
    if min_angle_deg > max_angle_deg:
        raise ValueError(
            f"min_angle_deg {min_angle_deg} > max_angle_deg {max_angle_deg}"
        )
    if not candles:
        return []
    last_index = len(candles) - 1
    groups: dict[tuple[int, str], list[TrendLine]] = {}
    for line in lines:
        groups.setdefault((line.second.index, line.kind), []).append(line)

    extensions: list[LineExtension] = []
    for (_, kind), group in sorted(groups.items()):
        second = group[0].second
        slope = sum(line.slope_price_per_bar for line in group) / len(group)
        angle = math.degrees(
            math.atan(abs(slope / second.price * 100.0) / scale_pct_per_bar)
        )
        if not min_angle_deg <= angle <= max_angle_deg:
            continue
        break_index = first_break_from(candles, second, slope, kind)
        extensions.append(
            LineExtension(
                second=second,
                kind=kind,
                angle_deg=angle,
                slope_price_per_bar=slope,
                end_index=last_index if break_index is None else break_index,
                broken=break_index is not None,
                sources=len(group),
            )
        )
    extensions.sort(key=lambda item: (item.confirmed_index, item.second.index))
    return extensions


def first_break_after(
    candles: Sequence[Candle], first: CausalExtremum, second: CausalExtremum
) -> int | None:
    """The first bar after the second point that breaks the extended line."""
    if first.kind != second.kind:
        raise ValueError(
            f"a line joins one kind only: {first.kind!r} and {second.kind!r}"
        )
    for index in range(second.index + 1, len(candles)):
        price = line_price_at(first, second, index)
        if candle_breaks(candles[index], price, first.kind):
            return index
    return None


def build_trend_lines(
    extrema: Sequence[CausalExtremum],
    candles: Sequence[Candle],
    *,
    min_angle_deg: float = DEFAULT_MIN_ANGLE_DEG,
    max_angle_deg: float = DEFAULT_MAX_ANGLE_DEG,
    scale_pct_per_bar: float = DEFAULT_ANGLE_SCALE_PCT_PER_BAR,
) -> list[TrendLine]:
    """Every valid pair of same-kind extrema, in time order of its end.

    Only extrema of the major scale take part: the caller passes what it has,
    the minor picture is a different series and must not be mixed in. A pair is
    dropped when it goes against the direction, when its angle is outside
    `[min_angle_deg, max_angle_deg]`, or when an interior candle breaks it.
    `candles` is the same series the extrema were found on, so an extremum
    index is a candle index. The dashed extension runs from the second point to
    the first break after it, or to the last bar when the line is still alive.
    """
    if min_angle_deg > max_angle_deg:
        raise ValueError(
            f"min_angle_deg {min_angle_deg} > max_angle_deg {max_angle_deg}"
        )
    if not candles:
        return []
    last_index = len(candles) - 1
    lines: list[TrendLine] = []
    for kind in (HIGH, LOW):
        points = sorted(
            (item for item in extrema if item.kind == kind),
            key=lambda item: item.index,
        )
        for left, first in enumerate(points):
            for second in points[left + 1 :]:
                if second.index <= first.index:
                    continue
                if not is_with_direction(first, second):
                    continue
                angle, slope = line_angle_deg(
                    first, second, scale_pct_per_bar=scale_pct_per_bar
                )
                if not min_angle_deg <= angle <= max_angle_deg:
                    continue
                if first_body_break(candles, first, second) is not None:
                    continue
                break_index = first_break_after(candles, first, second)
                lines.append(
                    TrendLine(
                        first=first,
                        second=second,
                        kind=kind,
                        angle_deg=angle,
                        slope_pct_per_bar=slope,
                        end_index=last_index if break_index is None else break_index,
                        broken=break_index is not None,
                    )
                )
    lines.sort(key=lambda line: (line.confirmed_index, line.first.index, line.second.index))
    return lines
