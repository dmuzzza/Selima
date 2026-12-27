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
    zone_index: int | None = None

    @property
    def alive(self) -> bool:
        return self.break_index is None


@dataclass(frozen=True)
class CausalZone:
    """A band of close levels of one kind, broken at its far boundary (ADR-057).

    `lo` and `hi` are the prices of the lower and the upper level as they were
    known at `confirmed_index`; a breakout runs into one boundary only: `hi`
    upward, `lo` downward. The zone exists from the bar both levels are
    confirmed, and its crossing is looked for strictly after that bar.
    """

    lo: float
    hi: float
    is_high: bool
    start_index: int
    confirmed_index: int
    members: int = 0
    member_prices: tuple[float, ...] = ()
    member_points: tuple[tuple[int, float], ...] = ()
    break_index: int | None = None
    break_direction: str | None = None

    @property
    def alive(self) -> bool:
        return self.break_index is None


@dataclass(frozen=True)
class CausalBand:
    """One version of a tradable band, valid on the bars `[confirmed_index, end_index)`.

    A level that gains another point is a different line from that bar on, and a
    zone moves when its members do, so the band the series ends with may not be
    the band an earlier bar saw. The strategy judges a breakout only by the bands
    that existed on the breakout bar: `known_at` is the whole point (ADR-059).
    """

    lo: float
    hi: float
    is_high: bool
    members: int
    confirmed_index: int
    end_index: int | None = None
    break_index: int | None = None
    break_direction: str | None = None
    zone_id: int | None = None
    level_id: int | None = None

    @property
    def alive(self) -> bool:
        return self.break_index is None

    @property
    def broken(self) -> bool:
        return self.break_index is not None and self.break_direction is not None

    def known_at(self, bar: int) -> bool:
        """True when this version of the band existed on `bar`."""
        if self.confirmed_index > bar:
            return False
        if self.end_index is not None and bar >= self.end_index:
            return False
        return self.break_index is None or self.break_index >= bar


@dataclass
class _Version:
    """Mutable state of one band version while the series is walked."""

    lo: float
    hi: float
    members: int
    born: int
    end: int | None = None
    break_index: int | None = None
    break_direction: str | None = None

    def close(self, bar: int) -> None:
        """Stop the version at `bar`: from there on the band is a different line."""
        if self.end is None:
            self.end = bar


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
    zoned: bool = False
    versions: list[_Version] = field(default_factory=list)

    @property
    def alive(self) -> bool:
        return self.break_index is None

    @property
    def current(self) -> _Version:
        return self.versions[-1]

    def open_version(self, born: int) -> None:
        """Start a version of this level with the price known on `born`."""
        self.versions.append(
            _Version(lo=self.price, hi=self.price, members=len(self.members), born=born)
        )


@dataclass
class _Zone:
    """Mutable state of a band of close levels while the series is walked."""

    is_high: bool
    groups: list[_Group]
    lo: float
    hi: float
    confirmed_index: int
    created: int = 0
    versions: list[_Version] = field(default_factory=list)
    break_index: int | None = None
    break_direction: str | None = None

    @property
    def alive(self) -> bool:
        return self.break_index is None

    @property
    def current(self) -> _Version:
        return self.versions[-1]

    @property
    def members(self) -> int:
        return sum(len(group.members) for group in self.groups)

    def refresh(self) -> None:
        prices = [group.price for group in self.groups]
        self.lo = min(prices)
        self.hi = max(prices)
        self.confirmed_index = max(group.confirmed_index for group in self.groups)

    def open_version(self, born: int) -> None:
        """Start a version of the zone with the boundaries known on `born`."""
        self.versions.append(
            _Version(lo=self.lo, hi=self.hi, members=self.members, born=born)
        )

    def close_version(self, bar: int) -> None:
        if self.versions:
            self.current.close(bar)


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
        if not group.zoned:
            # The level is a different line from this bar on: the version that
            # traded before is closed here, so no later bar judges by it.
            group.current.close(confirm)
            group.open_version(confirm)
        return
    group = _Group(
        is_high=is_high,
        members=[(member, price, confirm)],
        price=price,
        start_index=member,
        last_member_index=member,
        confirmed_index=confirm,
    )
    group.open_version(confirm)
    groups.append(group)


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


def _zone_direction(candle: Candle, zone: _Zone, break_pct: float) -> str | None:
    """Direction of a decisive crossing of a zone, or None.

    The boundary is the one the direction runs into: `hi` upward, `lo` downward.
    """
    if zone.is_high:
        threshold = zone.hi * break_pct / 100.0
        bullish = candle.close > candle.open
        return UP if bullish and candle.close - zone.hi > threshold else None
    threshold = zone.lo * break_pct / 100.0
    bearish = candle.close < candle.open
    return DOWN if bearish and zone.lo - candle.close > threshold else None


def _emit_zone(zones: list[_Zone], cluster: list[_Group], index: int) -> None:
    """Turn a run of close free levels into one zone, or leave it alone."""
    if len(cluster) < 2:
        return
    prices = [group.price for group in cluster]
    zone = _Zone(
        is_high=cluster[0].is_high,
        groups=list(cluster),
        lo=min(prices),
        hi=max(prices),
        confirmed_index=max(group.confirmed_index for group in cluster),
        created=index,
    )
    zone.open_version(index)
    zones.append(zone)
    for group in cluster:
        # From this bar the level is not a line of its own any more: its version
        # ends here and the zone takes over (ADR-059).
        group.current.close(index)
        group.zoned = True


def _form_zones(
    zones: list[_Zone], groups: list[_Group], rules: LevelRules, index: int
) -> None:
    """Pair up close free levels of one kind into zones.

    Levels are taken in price order and a run whose overall span stays within
    `merge_tolerance_pct` becomes one zone: a chain of three is one band, not
    two overlapping ones. The span is measured on the level prices, not on the
    extreme points behind them: the level is the line the strategy trades.
    """
    for is_high in (True, False):
        free = sorted(
            (group for group in groups if group.alive and not group.zoned and group.is_high == is_high),
            key=lambda group: group.price,
        )
        cluster: list[_Group] = []
        for group in free:
            if (
                cluster
                and band_span([item.price for item in cluster] + [group.price])
                > rules.merge_tolerance_pct
            ):
                _emit_zone(zones, cluster, index)
                cluster = []
            cluster.append(group)
        _emit_zone(zones, cluster, index)


def _update_zones(
    zones: list[_Zone],
    groups: list[_Group],
    rules: LevelRules,
    index: int,
    retired: list[_Zone],
) -> None:
    """Refresh the live zones and build the new ones after a confirmation."""
    for zone in zones:
        if not zone.alive:
            continue
        before = (zone.lo, zone.hi, zone.members)
        zone.refresh()
        if band_span([zone.lo, zone.hi]) > rules.merge_tolerance_pct:
            # A new member moved the level away: the band is no longer a band.
            zone.close_version(index)
            for group in zone.groups:
                group.zoned = False
                group.open_version(index)
            zone.groups = []
            continue
        if (zone.lo, zone.hi, zone.members) != before:
            # The band moved: what was known before this bar was another band.
            zone.close_version(index)
            zone.open_version(index)
    retired.extend(zone for zone in zones if not zone.groups)
    zones[:] = [zone for zone in zones if zone.groups]
    _form_zones(zones, groups, rules, index)


def _walk(
    candles: Sequence[Candle], rules: LevelRules
) -> tuple[list[_Group], list[_Zone], list[_Zone]]:
    """Walk the series bar by bar; returns the levels, the live zones, the retired.

    On bar `i` the extrema confirmed by this bar join their levels, close levels
    of one kind become a zone, then every live level and zone is checked for a
    decisive crossing. Every change of a line closes its version and opens a new
    one, so the bands of bar `i` are exactly what was known on bar `i` (ADR-059).
    """
    pending = _confirmations(candles, rules)
    groups: list[_Group] = []
    zones: list[_Zone] = []
    retired: list[_Zone] = []
    for index in range(len(candles)):
        confirmed = pending.get(index, [])
        for member, price, is_high in confirmed:
            _join(groups, candles, rules, member, price, is_high, index)
        if confirmed:
            _update_zones(zones, groups, rules, index, retired)
        for zone in zones:
            if zone.break_index is not None or index <= zone.confirmed_index:
                continue
            direction = _zone_direction(candles[index], zone, rules.break_pct)
            if direction is not None:
                zone.break_index = index
                zone.break_direction = direction
                zone.current.break_index = index
                zone.current.break_direction = direction
                for group in zone.groups:
                    group.break_index = index
                    group.break_direction = direction
        for group in groups:
            if group.break_index is not None or group.zoned or index <= group.confirmed_index:
                continue
            direction = _decisive_direction(
                candles[index], group.price, group.is_high, rules.break_pct
            )
            if direction is not None:
                group.break_index = index
                group.break_direction = direction
                group.current.break_index = index
                group.current.break_direction = direction
    return groups, zones, retired


def build_causal_bands(
    candles: Sequence[Candle], rules: LevelRules
) -> list[CausalBand]:
    """Every version of every band: the timeline the strategy trades on (ADR-059).

    A band is a level or a zone as it was known on a bar. Both move over time, so
    one series ends with a band that did not exist on the earlier bars; the
    strategy must not judge those bars by it.
    """
    if len(candles) < 2 * rules.window + 2:
        return []
    groups, zones, retired = _walk(candles, rules)
    bands: list[CausalBand] = []
    for ordinal, group in enumerate(groups):
        for version in group.versions:
            if version.end is not None and version.end <= version.born:
                continue
            bands.append(
                CausalBand(
                    lo=version.lo,
                    hi=version.hi,
                    is_high=group.is_high,
                    members=version.members,
                    confirmed_index=version.born,
                    end_index=version.end,
                    break_index=version.break_index,
                    break_direction=version.break_direction,
                    level_id=ordinal,
                )
            )
    for ordinal, zone in enumerate(sorted([*zones, *retired], key=lambda item: item.created)):
        for version in zone.versions:
            if version.end is not None and version.end <= version.born:
                continue
            bands.append(
                CausalBand(
                    lo=version.lo,
                    hi=version.hi,
                    is_high=zone.is_high,
                    members=version.members,
                    confirmed_index=version.born,
                    end_index=version.end,
                    break_index=version.break_index,
                    break_direction=version.break_direction,
                    zone_id=ordinal,
                )
            )
    return bands


def build_causal_structure(
    candles: Sequence[Candle], rules: LevelRules
) -> tuple[list[CausalLevel], list[CausalZone]]:
    """Levels and the zones built from them, both as known on their signal bar.

    The walk is strictly forward: on bar `i` the extrema confirmed by this bar
    join their levels, close levels of one kind become a zone, then every live
    level and zone is checked for a decisive crossing. The result is
    prefix-invariant: truncating the series cannot change a level or a zone
    that was already built, only remove the ones that came later.
    """
    if len(candles) < 2 * rules.window + 2:
        return [], []
    groups, zones, _ = _walk(candles, rules)

    zone_of: dict[int, int] = {}
    for zone_index, zone in enumerate(zones):
        for group in zone.groups:
            zone_of[id(group)] = zone_index
    levels = [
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
            zone_index=zone_of.get(id(group)),
        )
        for group in groups
    ]
    causal_zones = [
        CausalZone(
            lo=zone.lo,
            hi=zone.hi,
            is_high=zone.is_high,
            start_index=min(group.start_index for group in zone.groups),
            confirmed_index=zone.confirmed_index,
            members=sum(len(group.members) for group in zone.groups),
            member_prices=tuple(group.price for group in zone.groups),
            member_points=tuple(
                sorted(
                    (index, price)
                    for group in zone.groups
                    for index, price, _ in group.members
                )
            ),
            break_index=zone.break_index,
            break_direction=zone.break_direction,
        )
        for zone in zones
    ]
    return levels, causal_zones


def build_causal_levels(
    candles: Sequence[Candle], rules: LevelRules
) -> list[CausalLevel]:
    """Levels of the whole series, each with the price known on its signal bar."""
    levels, _ = build_causal_structure(candles, rules)
    return levels
