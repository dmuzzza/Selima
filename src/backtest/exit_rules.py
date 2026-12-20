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

    @property
    def wait_bars_after_exit(self) -> int:
        """Bars that must pass between an exit and the next entry."""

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

    The stop distance comes from `Signal.metadata[stop_offset_key]` — an
    absolute price distance, known at the signal close (`2.0 * ATR20_t`). The
    level itself is built from the actual entry price, so the strategy never
    needs the open of the entry bar to emit a signal: an absolute level there
    would be price look-ahead.
    """

    hold_bars: int = 3
    stop_offset_key: str = "stop_offset"
    # Bars that must pass between an exit and the next entry: H2a waits one bar
    # after the bar where the previous trade closed (ADR-038 п.5 уточнение).
    wait_bars_after_exit: int = 1

    def __post_init__(self) -> None:
        if self.hold_bars < 1:
            raise ValueError(f"hold_bars must be at least 1, got {self.hold_bars}")
        if self.wait_bars_after_exit < 0:
            raise ValueError(
                f"wait_bars_after_exit must be non-negative, got {self.wait_bars_after_exit}"
            )

    def entry_levels(
        self, entry_price: float, is_long: bool, signal: Signal
    ) -> tuple[float, float]:
        metadata = signal.metadata or {}
        offset = metadata.get(self.stop_offset_key)
        if offset is None:
            raise ValueError(
                f"exit rule needs '{self.stop_offset_key}' in Signal.metadata "
                f"(signal at {signal.timestamp}); the strategy must set it"
            )
        distance = float(offset)
        if distance <= 0:
            raise ValueError(
                f"'{self.stop_offset_key}' must be positive, got {distance} "
                f"(signal at {signal.timestamp})"
            )
        if is_long:
            return math.inf, entry_price - distance
        return -math.inf, entry_price + distance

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
            "stop_offset_key": self.stop_offset_key,
            "wait_bars_after_exit": self.wait_bars_after_exit,
            "last_bar": "stop and time exit both fill at the close",
        }


@dataclass(frozen=True)
class LevelStopTakeRule:
    """Stop at the broken level, take profit by timeframe (ADR-054).

    The stop price and the take profit percentage are known at the signal close
    and travel in `Signal.metadata`: the stop is `level ∓ level * stop_bps`, the
    take profit is built from the actual entry price, and a live counter level
    caps it (`tp_cap`). A percentage pair cannot express a stop that sits at the
    level, hence the rule.

    SL wins over TP inside one bar (ADR-012); a gap beyond a level fills at the
    open, not at the level.
    """

    stop_key: str = "stop_price"
    tp_key: str = "tp_percent"
    cap_key: str = "tp_cap"
    wait_bars_after_exit: int = 0

    def entry_levels(
        self, entry_price: float, is_long: bool, signal: Signal
    ) -> tuple[float, float]:
        metadata = signal.metadata or {}
        stop = metadata.get(self.stop_key)
        if stop is None:
            raise ValueError(
                f"exit rule needs '{self.stop_key}' in Signal.metadata "
                f"(signal at {signal.timestamp}); the strategy must set it"
            )
        tp_pct = metadata.get(self.tp_key)
        if tp_pct is None:
            raise ValueError(
                f"exit rule needs '{self.tp_key}' in Signal.metadata "
                f"(signal at {signal.timestamp}); the strategy must set it"
            )
        percent = float(tp_pct)
        take = entry_price * (1 + percent / 100.0) if is_long else entry_price * (1 - percent / 100.0)
        cap = metadata.get(self.cap_key)
        if cap is not None:
            take = min(take, float(cap)) if is_long else max(take, float(cap))
        return take, float(stop)

    def check(
        self,
        trade: Trade,
        candles: list[Candle],
        candle_idx: int,
        bar_duration: timedelta | None = None,
    ) -> ExitFill | None:
        bar = candles[candle_idx]
        is_long = trade.signal_type == "BULLISH"
        close_time = bar.open_time + bar_duration if bar_duration else bar.open_time
        if is_long:
            if bar.open <= trade.sl_level:
                return ExitFill(bar.open, "SL", "GAP", bar.open_time)
            if bar.low <= trade.sl_level:
                return ExitFill(trade.sl_level, "SL", "SL", close_time)
            if bar.open >= trade.tp_level:
                return ExitFill(bar.open, "TP", "TP", bar.open_time)
            if bar.high >= trade.tp_level:
                return ExitFill(trade.tp_level, "TP", "TP", close_time)
            return None
        if bar.open >= trade.sl_level:
            return ExitFill(bar.open, "SL", "GAP", bar.open_time)
        if bar.high >= trade.sl_level:
            return ExitFill(trade.sl_level, "SL", "SL", close_time)
        if bar.open <= trade.tp_level:
            return ExitFill(bar.open, "TP", "TP", bar.open_time)
        if bar.low <= trade.tp_level:
            return ExitFill(trade.tp_level, "TP", "TP", close_time)
        return None

    def describe(self) -> dict:
        return {
            "rule": "level_stop_tp",
            "stop": "at the broken level, filled at the next open on a gap",
            "take_profit": "by timeframe from the entry price, capped by a live counter level",
            "stop_key": self.stop_key,
            "tp_key": self.tp_key,
            "cap_key": self.cap_key,
            "wait_bars_after_exit": self.wait_bars_after_exit,
            "same_bar": "SL wins over TP",
        }


def build_exit_rule(spec: dict, *, where: str) -> BarExitRule:
    """Build a rule from its `config/tp_sl.json` block.

    Raises:
        ValueError: unknown rule name or an invalid `hold_bars`.
    """
    kind = spec.get("rule")
    if kind == "level_stop_tp":
        return LevelStopTakeRule()
    if kind != "time_stop":
        raise ValueError(
            f"{where}: unknown exit rule {kind!r} "
            "(expected 'time_stop' or 'level_stop_tp')"
        )
    return TimeStopExitRule(hold_bars=int(spec.get("hold_bars", 3)))
