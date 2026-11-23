"""Bar-level exit rules: exits a TP/SL percentage pair cannot express.

Percentage TP/SL is the default (ADR-019): levels are touched by `high`/`low`.
Some strategies exit differently — H2a (ADR-038) holds a fixed number of bars
and stops out on a close, filling at the next open. Encoding that as a
percentage would change the rules that were frozen before the count.

A rule is asked for two things only:

- `entry_levels()` — the TP/SL stored on the trade, so reports and the live
  description still have levels. A level of `inf` means "never triggers";
- `check()` — on every bar, whether this bar closes the trade and at what price.

`TradeSimulator(exit_rule=None)` keeps the percentage path byte-for-byte.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from src.market_data.models import Candle
    from src.strategies.base_strategy import Signal, Trade


@dataclass(frozen=True)
class ExitFill:
    """One closed exit: price, order type, reason and moment."""

    price: float
    exit_type: str  # "TP" | "SL" | "TIME"; decides limit vs market in costs
    reason: str  # "TIME" | "SL" | "SL_CLOSE"; says *how*, not just the order type
    time: datetime


class BarExitRule(Protocol):
    """Exits decided bar by bar, without percentage TP/SL levels."""

    def entry_levels(
        self, entry_price: float, is_long: bool, signal: Signal
    ) -> tuple[float, float]:
        """Return `(tp_level, sl_level)`; an infinite level never triggers."""

    def check(
        self,
        trade: Trade,
        candles: list[Candle],
        candle_idx: int,
        bar_duration: timedelta | None = None,
    ) -> ExitFill | None:
        """Return the exit when this bar closes the trade, else None."""

    def describe(self) -> dict:
        """JSON-ready description for reports."""


@dataclass(frozen=True)
class TimeStopExitRule:
    """Fixed holding period plus a stop decided by the close (H2a, ADR-038).

    `hold_bars` counts bars from the signal bar: entry at the open of `t+1`,
    exit at the close of `t + hold_bars`. The stop is checked on the close of
    every held bar and filled at the next open, so the entry bar's close is the
    first check. On the last held bar the stop and the time exit coincide and
    both fill at that close: waiting for the next open would be an overnight
    hold, which the rules forbid.

    The stop level comes from `Signal.metadata[stop_metadata_key]` — the ATR
    multiple is computed where the signal is detected, because the rule has no
    candles of its own.
    """

    hold_bars: int = 3
    stop_metadata_key: str = "stop_price"

    def __post_init__(self) -> None:
        if self.hold_bars < 1:
            raise ValueError(f"hold_bars must be at least 1, got {self.hold_bars}")

    def entry_levels(
        self, entry_price: float, is_long: bool, signal: Signal
    ) -> tuple[float, float]:
        metadata = signal.metadata or {}
        stop = metadata.get(self.stop_metadata_key)
        if stop is None:
            raise ValueError(
                f"exit rule needs '{self.stop_metadata_key}' in Signal.metadata "
                f"(signal at {signal.timestamp}); the strategy must set it"
            )
        stop_level = float(stop)
        if is_long:
            return math.inf, stop_level
        return -math.inf, stop_level

    def check(
        self,
        trade: Trade,
        candles: list[Candle],
        candle_idx: int,
        bar_duration: timedelta | None = None,
    ) -> ExitFill | None:
        entry_index = trade.entry_index
        last_index = entry_index + self.hold_bars - 1
        if candle_idx <= entry_index or candle_idx > last_index:
            return None

        # Stop decided by the previous bar's close, filled at this bar's open.
        if candles[candle_idx - 1].close <= trade.sl_level:
            return ExitFill(
                price=candles[candle_idx].open,
                exit_type="SL",
                reason="SL",
                time=candles[candle_idx].open_time,
            )

        if candle_idx == last_index:
            bar = candles[candle_idx]
            close_time = bar.open_time + bar_duration if bar_duration else bar.open_time
            if bar.close <= trade.sl_level:
                return ExitFill(
                    price=bar.close,
                    exit_type="SL",
                    reason="SL_CLOSE",
                    time=close_time,
                )
            return ExitFill(
                price=bar.close,
                exit_type="TIME",
                reason="TIME",
                time=close_time,
            )
        return None

    def describe(self) -> dict:
        return {
            "rule": "time_stop",
            "hold_bars": self.hold_bars,
            "stop": "close-based, filled at the next open",
            "stop_metadata_key": self.stop_metadata_key,
            "last_bar": "stop and time exit both fill at the close",
        }


def build_exit_rule(spec: dict, *, where: str) -> BarExitRule:
    """Build a rule from its `config/tp_sl.json` block.

    Raises:
        ValueError: unknown rule name or an invalid `hold_bars`.
    """
    kind = spec.get("rule")
    if kind != "time_stop":
        raise ValueError(f"{where}: unknown exit rule {kind!r} (expected 'time_stop')")
    return TimeStopExitRule(hold_bars=int(spec.get("hold_bars", 3)))
