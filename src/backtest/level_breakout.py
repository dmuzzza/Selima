"""Horizontal level breakout: causal levels, breakouts and filters (ADR-054).

The model was moved out of `out/` (three diverging implementations) into one
place. The rule set is frozen in `config/level_breakout.json`.

Causality is the point of this module. The snapshot page merges a level from
*all* its points and then measures the crossing from the last one; the price of
such a line is the average of points that are confirmed up to `window` bars
after the bar itself. At the moment of a signal those points are unknown, so a
line built that way carries future prices into the stop and the take profit.
Here a level is assembled bar by bar: only extrema confirmed by the current bar
(`member + window <= i`) join it, the price is the average of those members,
and a crossing is looked for strictly after the level is confirmed.

A level that later gains another point is a *different* line from then on: the
signal emitted on the earlier bar keeps the price that was known on that bar.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from src.market_data.models import Candle
from src.visualization.situation import (
    DOWN,
    UP,
    BodyExtremum,
    find_body_extrema,
    trading_candles,
)


@dataclass(frozen=True)
class LevelRules:
    """Numbers of the level model for one timeframe."""

    window: int = 15
    min_move_pct: float = 1.5
    break_pct: float = 0.3
    merge_tolerance_pct: float = 0.4
    max_span_bars: int = 150

    def __post_init__(self) -> None:
        if self.window < 1:
            raise ValueError(f"window must be >= 1, got {self.window}")
        if self.min_move_pct < 0:
            raise ValueError(f"min_move_pct must be >= 0, got {self.min_move_pct}")
        if self.break_pct <= 0:
            raise ValueError(f"break_pct must be positive, got {self.break_pct}")
        if self.merge_tolerance_pct < 0:
            raise ValueError(
                f"merge_tolerance_pct must be >= 0, got {self.merge_tolerance_pct}"
            )
        if self.max_span_bars < 0:
            raise ValueError(f"max_span_bars must be >= 0, got {self.max_span_bars}")


@dataclass(frozen=True)
class CausalLevel:
    """A level as it was known on its last change, with its crossing.

    `price` is the average of the members confirmed by `confirmed_index`;
    `break_index` is the first bar strictly after `confirmed_index` that closes
    beyond the line by more than `break_pct`.
    """

    price: float
    is_high: bool
    start_index: int
    last_member_index: int
    confirmed_index: int
    members: int = 1
    break_index: int | None = None
    break_direction: str | None = None
    member_points: tuple[tuple[int, float], ...] = ()

    @property
    def alive(self) -> bool:
        return self.break_index is None


@dataclass
class _Group:
    """Mutable state of a level while the series is walked bar by bar."""

    is_high: bool
    members: list[tuple[int, float, int]] = field(default_factory=list)
    price: float = 0.0
    start_index: int = 0
    last_member_index: int = 0
    confirmed_index: int = 0
    break_index: int | None = None
    break_direction: str | None = None

    @property
    def alive(self) -> bool:
        return self.break_index is None


def band_span(prices: Sequence[float]) -> float:
    """Width of a price band as a percent of its mean: `(max - min) / mean * 100`."""
    mean = sum(prices) / len(prices)
    return (max(prices) - min(prices)) / mean * 100.0 if mean else 0.0


def _decisive_direction(
    candle: Candle, price: float, is_high: bool, break_pct: float
) -> str | None:
    """Direction of a decisive crossing of this bar, or None.

    A high level is broken only by a bullish body closing above it, a low level
    only by a bearish body closing below: the same rule as `situation._find_break`.
    """
    threshold = price * break_pct / 100.0
    bullish = candle.close > candle.open
    bearish = candle.close < candle.open
    if is_high:
        return UP if bullish and candle.close - price > threshold else None
    return DOWN if bearish and price - candle.close > threshold else None


def _crossed_between(
    candles: Sequence[Candle],
    start_index: int,
    end_index: int,
    price: float,
    is_high: bool,
    break_pct: float,
) -> bool:
    """True when a bar in `start_index + 1 .. end_index` crosses the line."""
    for index in range(start_index + 1, min(end_index, len(candles) - 1) + 1):
        if _decisive_direction(candles[index], price, is_high, break_pct):
            return True
    return False


def _join(
    groups: list[_Group],
    candles: Sequence[Candle],
    rules: LevelRules,
    member: int,
    price: float,
    is_high: bool,
    confirm: int,
) -> None:
    """Attach a confirmed extremum to an existing level or open a new one."""
    for group in groups:
        if group.is_high != is_high or not group.alive:
            continue
        prices = [item[1] for item in group.members] + [price]
        if band_span(prices) > rules.merge_tolerance_pct:
            continue
        if member - group.start_index > rules.max_span_bars:
            continue
        if _crossed_between(
            candles,
            group.last_member_index,
            member,
            group.price,
            group.is_high,
            rules.break_pct,
        ):
            continue
        group.members.append((member, price, confirm))
        group.price = sum(prices) / len(prices)
        group.last_member_index = member
        group.confirmed_index = max(group.confirmed_index, confirm)
        return
    groups.append(
        _Group(
            is_high=is_high,
            members=[(member, price, confirm)],
            price=price,
            start_index=member,
            last_member_index=member,
            confirmed_index=confirm,
        )
    )


def _confirmations(
    candles: Sequence[Candle], rules: LevelRules
) -> dict[int, list[tuple[int, float, bool]]]:
    """Extrema keyed by the bar that confirms them: `member + window`.

    An extremum needs `window` bars on both sides, so it is known only at the
    close of `member + window`; before that bar it cannot build a level.
    """
    trading, index_map = trading_candles(candles)
    if len(trading) < 2 * rules.window + 1:
        return {}
    extrema: list[BodyExtremum] = find_body_extrema(
        trading, window=rules.window, min_move_pct=rules.min_move_pct
    )
    pending: dict[int, list[tuple[int, float, bool]]] = {}
    for extremum in extrema:
        confirm_trading = extremum.index + rules.window
        if confirm_trading >= len(trading):
            continue
        pending.setdefault(index_map[confirm_trading], []).append(
            (index_map[extremum.index], extremum.price, extremum.is_high)
        )
    return pending


def build_causal_levels(
    candles: Sequence[Candle], rules: LevelRules
) -> list[CausalLevel]:
    """Levels of the whole series, each with the price known on its signal bar.

    The walk is strictly forward: on bar `i` the extrema confirmed by this bar
    join their levels, then every live level is checked for a decisive crossing.
    The result is prefix-invariant: truncating the series cannot change a level
    that was already built, only remove the levels that came later.
    """
    if len(candles) < 2 * rules.window + 2:
        return []
    pending = _confirmations(candles, rules)
    groups: list[_Group] = []
    for index in range(len(candles)):
        for member, price, is_high in pending.get(index, []):
            _join(groups, candles, rules, member, price, is_high, index)
        for group in groups:
            if group.break_index is None and index > group.confirmed_index:
                direction = _decisive_direction(
                    candles[index], group.price, group.is_high, rules.break_pct
                )
                if direction is not None:
                    group.break_index = index
                    group.break_direction = direction
    return [
        CausalLevel(
            price=group.price,
            is_high=group.is_high,
            start_index=group.start_index,
            last_member_index=group.last_member_index,
            confirmed_index=group.confirmed_index,
            members=len(group.members),
            break_index=group.break_index,
            break_direction=group.break_direction,
            member_points=tuple((index, price) for index, price, _ in group.members),
        )
        for group in groups
    ]
