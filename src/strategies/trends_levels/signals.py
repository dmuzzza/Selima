"""Entry signals of Trends Levels: the break of a dashed trend line (ADR-067).

A signal is the bar where a dashed extension (`LineExtension`, ADR-065) stops:
the break candle is the candle of the opposite colour that closes beyond the
line. A line of highs (red) broken by a green candle gives a BULLISH signal; a
line of lows (green) broken by a red candle gives a BEARISH one.

Causality: the line exists from `second.confirmed_index` on, so a break found
before that bar is not a signal at all — the line was already broken when it
became known. Only the bar of the break is used: the entry itself is filled by
the shared simulator on the open of the next bar (the next weekday bar for this
strategy, `TrendsLevelsStrategy.entry_bar`).

One signal per bar: several extensions may be broken on the same candle. The
strongest break (the largest distance of the close beyond the line) decides the
direction; all broken lines travel in `TrendSignal.lines` for the report.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from src.market_data.models import Candle
from src.visualization.swings import HIGH, LOW

from .config import get_default_config
from .extrema import find_causal_extrema
from .lines import LineExtension, build_trend_lines, merge_extensions

BULLISH = "BULLISH"
BEARISH = "BEARISH"


@dataclass(frozen=True)
class BrokenLine:
    """One dashed extension broken on the signal bar."""

    kind: str
    angle_deg: float
    line_price: float
    sources: int
    second_index: int


@dataclass(frozen=True)
class TrendSignal:
    """One break bar: the direction, the broken line and the bar close."""

    break_index: int
    kind: str
    direction: str
    line_price: float
    close: float
    angle_deg: float
    sources: int
    lines: tuple[BrokenLine, ...] = ()

    @property
    def distance_pct(self) -> float:
        """How far the close went beyond the line, percent of the line price."""
        if self.line_price <= 0:
            return 0.0
        return abs(self.close - self.line_price) / self.line_price * 100.0


@dataclass(frozen=True)
class SignalScan:
    """Signals of a series plus the counters that explain the exclusions."""

    signals: tuple[TrendSignal, ...] = ()
    extensions: int = 0
    broken: int = 0
    broken_before_known: int = 0
    bars_with_many: int = 0

    def describe(self) -> dict:
        return {
            "signals": len(self.signals),
            "extensions": self.extensions,
            "broken": self.broken,
            "broken_before_known": self.broken_before_known,
            "bars_with_many": self.bars_with_many,
        }


def direction_of(kind: str) -> str:
    """A line of highs broken upward is bullish, a line of lows downward bearish."""
    if kind == HIGH:
        return BULLISH
    if kind == LOW:
        return BEARISH
    raise ValueError(f"unknown line kind: {kind!r}")


def extensions_of(candles: Sequence[Candle], config: dict) -> list[LineExtension]:
    """The same chain the page draws: extrema, trend lines, merged extensions."""
    extrema = find_causal_extrema(
        candles,
        window=int(config["window"]),
        min_move_pct=float(config["min_move_pct"]),
    )
    lines = build_trend_lines(
        extrema,
        candles,
        min_angle_deg=float(config["line_min_angle_deg"]),
        max_angle_deg=float(config["line_max_angle_deg"]),
        scale_pct_per_bar=float(config["line_angle_scale_pct_per_bar"]),
    )
    return merge_extensions(
        lines,
        candles,
        min_angle_deg=float(config["line_min_angle_deg"]),
        max_angle_deg=float(config["line_max_angle_deg"]),
        scale_pct_per_bar=float(config["line_angle_scale_pct_per_bar"]),
    )


def _priority(line: LineExtension, close: float) -> tuple[float, int, int]:
    """Strongest break first: distance beyond the line, then sources, then age."""
    price = line.price_at(line.end_index)
    distance = abs(close - price) / price if price > 0 else 0.0
    return (distance, line.sources, -line.second.index)


def scan_signals(
    candles: Sequence[Candle],
    config: dict | None = None,
    *,
    timeframe: str = "4h",
) -> SignalScan:
    """Every break of a known dashed extension, one signal per bar.

    `candles` is the series the model works on (weekend bars already dropped by
    the caller): indexes of the result are indexes of this series.
    """
    cfg = config if config is not None else get_default_config(timeframe)
    if not candles:
        return SignalScan()

    extensions = extensions_of(candles, cfg)
    by_bar: dict[int, list[LineExtension]] = {}
    broken = 0
    before_known = 0
    for item in extensions:
        if not item.broken:
            continue
        broken += 1
        # The line was broken before it became known: at the break bar the model
        # could not have drawn it, so it is not a signal (no look-ahead).
        if item.end_index < item.confirmed_index:
            before_known += 1
            continue
        by_bar.setdefault(item.end_index, []).append(item)

    signals: list[TrendSignal] = []
    bars_with_many = 0
    for break_index in sorted(by_bar):
        group = by_bar[break_index]
        if len(group) > 1:
            bars_with_many += 1
        close = candles[break_index].close
        chosen = max(group, key=lambda item: _priority(item, close))
        lines = tuple(
            BrokenLine(
                kind=item.kind,
                angle_deg=round(item.angle_deg, 2),
                line_price=round(item.price_at(break_index), 4),
                sources=item.sources,
                second_index=item.second.index,
            )
            for item in sorted(group, key=lambda item: (item.kind, item.second.index))
        )
        signals.append(
            TrendSignal(
                break_index=break_index,
                kind=chosen.kind,
                direction=direction_of(chosen.kind),
                line_price=round(chosen.price_at(break_index), 4),
                close=close,
                angle_deg=chosen.angle_deg,
                sources=chosen.sources,
                lines=lines,
            )
        )
    return SignalScan(
        signals=tuple(signals),
        extensions=len(extensions),
        broken=broken,
        broken_before_known=before_known,
        bars_with_many=bars_with_many,
    )


def find_trend_signals(
    candles: Sequence[Candle],
    config: dict | None = None,
    *,
    timeframe: str = "4h",
) -> list[TrendSignal]:
    """The signals only: `scan_signals(...).signals` as a list."""
    return list(scan_signals(candles, config, timeframe=timeframe).signals)
