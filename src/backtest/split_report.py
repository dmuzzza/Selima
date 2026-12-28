"""Split-take report: pooled metrics, breakdowns and win/loss features.

Pure functions over closed trades: no database, no files, no clock. The caller
builds `TradeRow` from a strategy run (`build_row`) and hands the rows here.

Everything a row knows is known at the entry bar: the confirmation age, the
counter-level distance, the zone width, ATR and the volume ratio are computed
from bars up to the break bar (ADR-060).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

TAKES = 3
ATR_PERIOD = 14
VOLUME_PERIOD = 20


@dataclass(frozen=True)
class TradeRow:
    """One closed trade with the features that were visible at its entry."""

    ticker: str
    timeframe: str
    variant: str  # "split" (ADR-058) | "single" (one take, the baseline)
    direction: str  # "LONG" | "SHORT"
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    pnl_net: float
    pnl_gross: float
    pnl_price: float
    exit_reason: str
    stop_kind: str  # "TP" | "BE" | "LOCK" | "SL" | "TIME"
    bars_held: int
    takes: int
    stop_distance_pct: float
    cap_distance_pct: float | None
    confirm_age_bars: int
    level_members: int
    in_zone: bool
    zone_width_pct: float | None
    atr_pct: float
    volume_ratio: float
    break_strength_pct: float
    hour: int
    weekday: int


@dataclass(frozen=True)
class Summary:
    """Pooled numbers for one slice of the same trades."""

    trades: int
    wins: int
    win_rate: float
    net: float
    gross: float
    price: float
    profit_factor: float
    avg_win: float
    avg_loss: float
    expectancy: float
    max_drawdown: float
    takes: tuple[int, int, int]

    def describe(self) -> dict[str, Any]:
        return {
            "trades": self.trades,
            "wins": self.wins,
            "win_rate": round(self.win_rate, 2),
            "net": round(self.net, 2),
            "gross": round(self.gross, 2),
            "price": round(self.price, 2),
            "profit_factor": round(self.profit_factor, 3),
            "avg_win": round(self.avg_win, 2),
            "avg_loss": round(self.avg_loss, 2),
            "expectancy": round(self.expectancy, 2),
            "max_drawdown": round(self.max_drawdown, 2),
            "takes": list(self.takes),
        }


@dataclass(frozen=True)
class MonthRow:
    """One calendar month of exits."""

    month: str
    trades: int
    wins: int
    win_rate: float
    net: float

    def describe(self) -> dict[str, Any]:
        return {
            "month": self.month,
            "trades": self.trades,
            "wins": self.wins,
            "win_rate": round(self.win_rate, 2),
            "net": round(self.net, 2),
        }


@dataclass(frozen=True)
class FeatureCompare:
    """A win/loss comparison: mean for numbers, share for flags."""

    name: str
    kind: str  # "mean" | "share"
    win_value: float
    loss_value: float
    lift: float
    z: float

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "win": round(self.win_value, 3),
            "loss": round(self.loss_value, 3),
            "lift": round(self.lift, 3),
            "z": round(self.z, 2),
        }


def atr_percent(candles: Sequence[Any], index: int, period: int = ATR_PERIOD) -> float:
    """ATR as a percent of the close, using bars up to `index` only."""
    start = max(1, index - period + 1)
    ranges: list[float] = []
    for position in range(start, index + 1):
        bar = candles[position]
        previous = candles[position - 1].close
        ranges.append(
            max(bar.high - bar.low, abs(bar.high - previous), abs(bar.low - previous))
        )
    if not ranges:
        return 0.0
    close = candles[index].close
    if close <= 0:
        return 0.0
    return sum(ranges) / len(ranges) / close * 100.0


def volume_ratio(candles: Sequence[Any], index: int, period: int = VOLUME_PERIOD) -> float:
    """Break bar volume against the average of the bars before it."""
    start = max(0, index - period)
    previous = [candles[position].volume for position in range(start, index)]
    if not previous:
        return 1.0
    average = sum(previous) / len(previous)
    if average <= 0:
        return 1.0
    return candles[index].volume / average


def stop_kind(trade: Any) -> str:
    """How the position ended: full take, break-even stop, locked stop, stop."""
    parts = list(getattr(trade, "partials", []) or [])
    if not parts:
        reason = trade.exit_reason or trade.exit_type or "SL"
        if reason == "TP":
            return "TP"
        if reason == "TIME":
            return "TIME"
        return "SL"
    last = parts[-1]
    if last.exit_type == "TP":
        return "TP"
    if last.exit_type == "TIME":
        return "TIME"
    entry = trade.raw_entry_price if trade.raw_entry_price is not None else trade.entry_price
    if entry and abs(last.raw_price - entry) / entry < 1e-4:
        return "BE"
    long = trade.is_long()
    in_profit = last.raw_price > entry if long else last.raw_price < entry
    return "LOCK" if in_profit else "SL"


def build_row(
    trade: Any,
    signal: Any,
    candles: Sequence[Any],
    *,
    ticker: str,
    timeframe: str,
    variant: str,
) -> TradeRow:
    """Turn one closed trade into a row with the features known at entry."""
    metadata = dict(getattr(signal, "metadata", None) or {})
    break_index = int(getattr(signal, "candle_index", trade.entry_index - 1))
    entry = float(trade.entry_price)
    long = trade.is_long()
    direction = 1.0 if long else -1.0

    stop_price = metadata.get("stop_price")
    stop_distance = (
        abs(entry - float(stop_price)) / entry * 100.0 if stop_price is not None else 0.0
    )
    cap = metadata.get("tp_cap")
    cap_distance = (
        abs(float(cap) - entry) / entry * 100.0 if cap is not None else None
    )
    zone_lo = metadata.get("zone_lo")
    zone_hi = metadata.get("zone_hi")
    in_zone = zone_lo is not None and zone_hi is not None
    zone_width = None
    if zone_lo is not None and zone_hi is not None:
        zone_width = (float(zone_hi) - float(zone_lo)) / entry * 100.0
    level_price = metadata.get("level_price")
    break_strength = (
        (candles[break_index].close - float(level_price)) / float(level_price)
        * 100.0 * direction
        if level_price
        else 0.0
    )
    confirm_index = int(metadata.get("confirm_index", break_index))
    takes = sum(1 for part in (trade.partials or []) if part.exit_type == "TP")
    exit_time = trade.exit_time or trade.entry_time
    exit_index = trade.exit_index if trade.exit_index is not None else trade.entry_index

    return TradeRow(
        ticker=ticker,
        timeframe=timeframe,
        variant=variant,
        direction="LONG" if long else "SHORT",
        entry_time=trade.entry_time,
        exit_time=exit_time,
        entry_price=entry,
        pnl_net=float(trade.pnl_net or 0.0),
        pnl_gross=float(trade.pnl_gross if trade.pnl_gross is not None else trade.pnl_net or 0.0),
        pnl_price=float(trade.pnl_price if trade.pnl_price is not None else trade.pnl_gross or 0.0),
        exit_reason=str(trade.exit_reason or trade.exit_type or ""),
        stop_kind=stop_kind(trade),
        bars_held=int(exit_index) - int(trade.entry_index),
        takes=takes,
        stop_distance_pct=stop_distance,
        cap_distance_pct=cap_distance,
        confirm_age_bars=max(0, break_index - confirm_index),
        level_members=int(metadata.get("level_members", 1)),
        in_zone=in_zone,
        zone_width_pct=zone_width,
        atr_pct=atr_percent(candles, break_index),
        volume_ratio=volume_ratio(candles, break_index),
        break_strength_pct=break_strength,
        hour=trade.entry_time.hour,
        weekday=trade.entry_time.weekday(),
    )


def _sorted_by_exit(rows: Iterable[TradeRow]) -> list[TradeRow]:
    return sorted(rows, key=lambda row: row.exit_time)


def max_drawdown(rows: Sequence[TradeRow]) -> float:
    """Deepest peak-to-trough drop of the cumulative net PnL."""
    equity = 0.0
    peak = 0.0
    worst = 0.0
    for row in _sorted_by_exit(rows):
        equity += row.pnl_net
        peak = max(peak, equity)
        worst = min(worst, equity - peak)
    return worst


def summarize(rows: Sequence[TradeRow]) -> Summary:
    """Pooled metrics for a set of closed trades."""
    items = list(rows)
    wins = [row for row in items if row.pnl_net > 0]
    losses = [row for row in items if row.pnl_net <= 0]
    net = sum(row.pnl_net for row in items)
    gross = sum(row.pnl_gross for row in items)
    price = sum(row.pnl_price for row in items)
    gain = sum(row.pnl_net for row in wins)
    pain = -sum(row.pnl_net for row in losses)
    takes = [0, 0, 0]
    for row in items:
        for step in range(min(row.takes, TAKES)):
            takes[step] += 1
    return Summary(
        trades=len(items),
        wins=len(wins),
        win_rate=len(wins) / len(items) * 100.0 if items else 0.0,
        net=net,
        gross=gross,
        price=price,
        profit_factor=gain / pain if pain > 0 else (math.inf if gain > 0 else 0.0),
        avg_win=gain / len(wins) if wins else 0.0,
        avg_loss=-pain / len(losses) if losses else 0.0,
        expectancy=net / len(items) if items else 0.0,
        max_drawdown=max_drawdown(items),
        takes=(takes[0], takes[1], takes[2]),
    )


def by_ticker(rows: Sequence[TradeRow]) -> list[tuple[str, Summary]]:
    """Per-ticker summaries, best net first."""
    groups: dict[str, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.ticker, []).append(row)
    ordered = sorted(groups.items(), key=lambda item: summarize(item[1]).net, reverse=True)
    return [(ticker, summarize(items)) for ticker, items in ordered]


def by_timeframe(rows: Sequence[TradeRow]) -> list[tuple[str, Summary]]:
    """Per-timeframe summaries, in timeframe order."""
    groups: dict[str, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.timeframe, []).append(row)
    return [(tf, summarize(groups[tf])) for tf in sorted(groups)]


def by_ticker_timeframe(rows: Sequence[TradeRow]) -> list[tuple[str, str, Summary]]:
    """Per-ticker per-timeframe summaries, ticker first, then timeframe."""
    groups: dict[tuple[str, str], list[TradeRow]] = {}
    for row in rows:
        groups.setdefault((row.ticker, row.timeframe), []).append(row)
    return [
        (ticker, timeframe, summarize(groups[(ticker, timeframe)]))
        for ticker, timeframe in sorted(groups)
    ]


def by_direction(rows: Sequence[TradeRow]) -> list[tuple[str, Summary]]:
    groups: dict[str, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.direction, []).append(row)
    return [(name, summarize(groups[name])) for name in sorted(groups)]


def by_month(rows: Sequence[TradeRow]) -> list[MonthRow]:
    """Calendar months of exits, oldest first."""
    groups: dict[str, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.exit_time.strftime("%Y-%m"), []).append(row)
    months: list[MonthRow] = []
    for month in sorted(groups):
        items = groups[month]
        wins = sum(1 for row in items if row.pnl_net > 0)
        months.append(
            MonthRow(
                month=month,
                trades=len(items),
                wins=wins,
                win_rate=wins / len(items) * 100.0 if items else 0.0,
                net=sum(row.pnl_net for row in items),
            )
        )
    return months


def by_year(rows: Sequence[TradeRow]) -> list[tuple[int, Summary]]:
    """Calendar years of exits, oldest first."""
    groups: dict[int, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.exit_time.year, []).append(row)
    return [(year, summarize(groups[year])) for year in sorted(groups)]


def by_weekday(rows: Sequence[TradeRow]) -> list[tuple[int, Summary]]:
    groups: dict[int, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.weekday, []).append(row)
    return [(day, summarize(groups[day])) for day in sorted(groups)]


def by_hour(rows: Sequence[TradeRow]) -> list[tuple[int, Summary]]:
    groups: dict[int, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.hour, []).append(row)
    return [(hour, summarize(groups[hour])) for hour in sorted(groups)]


def exit_breakdown(rows: Sequence[TradeRow]) -> list[tuple[str, int, float]]:
    """How positions ended: count and net PnL per stop kind."""
    groups: dict[str, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.stop_kind, []).append(row)
    return [
        (kind, len(groups[kind]), sum(row.pnl_net for row in groups[kind]))
        for kind in sorted(groups)
    ]


def takes_breakdown(rows: Sequence[TradeRow]) -> list[tuple[int, int, float]]:
    """How many takes were filled: count and net PnL per number of takes."""
    groups: dict[int, list[TradeRow]] = {}
    for row in rows:
        groups.setdefault(row.takes, []).append(row)
    return [
        (takes, len(groups[takes]), sum(row.pnl_net for row in groups[takes]))
        for takes in sorted(groups)
    ]


def equity_curve(rows: Sequence[TradeRow], points: int = 400) -> list[tuple[str, float]]:
    """Cumulative net PnL over exit time, thinned to at most `points` points."""
    items = _sorted_by_exit(rows)
    if not items:
        return []
    curve: list[tuple[str, float]] = []
    total = 0.0
    for row in items:
        total += row.pnl_net
        curve.append((row.exit_time.strftime("%Y-%m-%d"), total))
    if len(curve) <= points:
        return curve
    step = len(curve) / points
    thinned = [curve[min(len(curve) - 1, int(position * step))] for position in range(points)]
    thinned[-1] = curve[-1]
    return thinned


def _lift(loss_value: float, win_value: float, kind: str) -> float:
    """How much more common (or larger) a feature is in losses.

    Shares are smoothed by one percentage point: a flag that never fires in
    winners still gets a finite lift instead of an infinity that JSON cannot
    carry.
    """
    if kind == "share":
        return (loss_value + 0.01) / (win_value + 0.01)
    return loss_value / win_value if win_value else 0.0


def _share_z(win_share: float, win_n: int, loss_share: float, loss_n: int) -> float:
    """Two-proportion z statistic for a flag (positive: more common in losses)."""
    if win_n == 0 or loss_n == 0:
        return 0.0
    pooled = (win_share * win_n + loss_share * loss_n) / (win_n + loss_n)
    error = math.sqrt(max(pooled * (1.0 - pooled) * (1.0 / win_n + 1.0 / loss_n), 1e-12))
    return (loss_share - win_share) / error


def _mean_z(win_values: Sequence[float], loss_values: Sequence[float]) -> float:
    """Welch t statistic for a number (positive: larger in losses)."""
    if len(win_values) < 2 or len(loss_values) < 2:
        return 0.0
    win_mean = sum(win_values) / len(win_values)
    loss_mean = sum(loss_values) / len(loss_values)
    win_var = sum((value - win_mean) ** 2 for value in win_values) / (len(win_values) - 1)
    loss_var = sum((value - loss_mean) ** 2 for value in loss_values) / (len(loss_values) - 1)
    error = math.sqrt(win_var / len(win_values) + loss_var / len(loss_values))
    if error <= 0:
        return 0.0
    return (loss_mean - win_mean) / error


def feature_compare(rows: Sequence[TradeRow]) -> list[FeatureCompare]:
    """Compare win and loss trades on the features known at entry.

    Positive `z` means the feature is more common (or larger) in losses; the
    `lift` is loss/win for shares and loss/win ratio for means.
    """
    items = list(rows)
    wins = [row for row in items if row.pnl_net > 0]
    losses = [row for row in items if row.pnl_net <= 0]
    if not wins or not losses:
        return []

    numbers: list[tuple[str, list[float], list[float]]] = [
        (
            "stop_distance_pct",
            [row.stop_distance_pct for row in wins],
            [row.stop_distance_pct for row in losses],
        ),
        ("atr_pct", [row.atr_pct for row in wins], [row.atr_pct for row in losses]),
        (
            "volume_ratio",
            [row.volume_ratio for row in wins],
            [row.volume_ratio for row in losses],
        ),
        (
            "break_strength_pct",
            [row.break_strength_pct for row in wins],
            [row.break_strength_pct for row in losses],
        ),
        (
            "confirm_age_bars",
            [float(row.confirm_age_bars) for row in wins],
            [float(row.confirm_age_bars) for row in losses],
        ),
        (
            "level_members",
            [float(row.level_members) for row in wins],
            [float(row.level_members) for row in losses],
        ),
        (
            "cap_distance_pct",
            [row.cap_distance_pct for row in wins if row.cap_distance_pct is not None],
            [row.cap_distance_pct for row in losses if row.cap_distance_pct is not None],
        ),
        (
            "zone_width_pct",
            [row.zone_width_pct for row in wins if row.zone_width_pct is not None],
            [row.zone_width_pct for row in losses if row.zone_width_pct is not None],
        ),
    ]

    flags: list[tuple[str, list[bool], list[bool]]] = [
        ("in_zone", [row.in_zone for row in wins], [row.in_zone for row in losses]),
        (
            "has_cap",
            [row.cap_distance_pct is not None for row in wins],
            [row.cap_distance_pct is not None for row in losses],
        ),
        ("long", [row.direction == "LONG" for row in wins], [row.direction == "LONG" for row in losses]),
        (
            "monday",
            [row.weekday == 0 for row in wins],
            [row.weekday == 0 for row in losses],
        ),
        (
            "friday",
            [row.weekday == 4 for row in wins],
            [row.weekday == 4 for row in losses],
        ),
    ]

    result: list[FeatureCompare] = []
    for name, win_values, loss_values in numbers:
        if not win_values or not loss_values:
            continue
        win_mean = sum(win_values) / len(win_values)
        loss_mean = sum(loss_values) / len(loss_values)
        result.append(
            FeatureCompare(
                name=name,
                kind="mean",
                win_value=win_mean,
                loss_value=loss_mean,
                lift=_lift(loss_mean, win_mean, "mean"),
                z=_mean_z(win_values, loss_values),
            )
        )
    for name, win_flags, loss_flags in flags:
        win_share = sum(win_flags) / len(win_flags)
        loss_share = sum(loss_flags) / len(loss_flags)
        result.append(
            FeatureCompare(
                name=name,
                kind="share",
                win_value=win_share,
                loss_value=loss_share,
                lift=_lift(loss_share, win_share, "share"),
                z=_share_z(win_share, len(win_flags), loss_share, len(loss_flags)),
            )
        )
    result.sort(key=lambda item: abs(item.z), reverse=True)
    return result


def buckets(
    rows: Sequence[TradeRow], field: str, parts: int = 4
) -> list[tuple[str, Summary]]:
    """Split trades into equal-count buckets of one feature and summarise each.

    Buckets are cut on the feature itself, which is known at entry; the PnL of
    a bucket is what the trades in it did afterwards. Labels show the range.
    """
    pairs: list[tuple[float, TradeRow]] = []
    for item in rows:
        value = getattr(item, field, None)
        if value is None:
            continue
        pairs.append((float(value), item))
    if len(pairs) < parts:
        return []
    pairs.sort(key=lambda pair: pair[0])
    size = len(pairs) / parts
    result: list[tuple[str, Summary]] = []
    for index in range(parts):
        start = int(index * size)
        stop = len(pairs) if index == parts - 1 else int((index + 1) * size)
        chunk = pairs[start:stop]
        if not chunk:
            continue
        label = f"{chunk[0][0]:.3g} .. {chunk[-1][0]:.3g}"
        result.append((label, summarize([pair[1] for pair in chunk])))
    return result


def extremes(rows: Sequence[TradeRow], limit: int = 10) -> tuple[list[TradeRow], list[TradeRow]]:
    """Best and worst closed trades by net PnL."""
    ordered = sorted(rows, key=lambda row: row.pnl_net)
    return list(reversed(ordered[-limit:])), ordered[:limit]
