"""Level breakout strategy: horizontal level broken by a body (ADR-054).

The model was moved out of `out/` where it lived in three diverging copies. Only
`detect_signals()` is written here; entries, exits and PnL belong to the shared
engine.

Raw strategy: no runs, no verdict, live trading is blocked. The exits are named
by the `by_rule` block in `config/tp_sl.json` (`level_stop_tp`), the numbers —
stop width, take profit, filters — come from `config/level_breakout.json`.

Filters use the price known at the signal close (`close` of the breakout bar),
never the open of the entry bar: the open of the next bar does not exist when
the signal is decided, and a filter built on it is look-ahead.
"""

from __future__ import annotations

import logging

from src.backtest.level_breakout import CausalLevel, LevelRules, build_causal_levels
from src.market_data.models import Candle
from src.strategies.base_strategy import BaseStrategy, Signal
from src.strategies.strategy_registry import register_strategy
from src.visualization.situation import UP

from .config import get_config

logger = logging.getLogger(__name__)


class LiveNotSupportedError(RuntimeError):
    """Raised when a raw, backtest-only strategy is asked to trade live."""


@register_strategy
class LevelBreakoutStrategy(BaseStrategy):
    """Breakout of a horizontal body-extremum level, one position per series."""

    code = "level_breakout"
    name = "Level Breakout"
    description = (
        "Breakout of a horizontal level built from body extrema; stop at the "
        "level, take profit by timeframe (raw model, ADR-054)"
    )

    def __init__(
        self, timeframe: str, config: dict | None = None, debug: bool = False
    ) -> None:
        super().__init__(timeframe, get_config(timeframe, config), debug)
        self.rules = LevelRules(
            window=int(self.config["window"]),
            min_move_pct=float(self.config["min_move_pct"]),
            break_pct=float(self.config["break_pct"]),
            merge_tolerance_pct=float(self.config["merge_tolerance_pct"]),
            max_span_bars=int(self.config["max_span_bars"]),
        )
        self.stop_bps = float(self.config["stop_bps"])
        self.take_percent = float(self.config["take_profit_percent"]) * float(
            self.config.get("tp_multiplier", 1.0)
        )
        self.gap_max_pct = float(self.config["gap_max_pct"])
        self.counter_level_pct = float(self.config["counter_level_pct"])

    @property
    def min_candles(self) -> int:
        """One extremum needs `window` bars on both sides, plus a bar to break it."""
        return 2 * self.rules.window + 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        """Every causal level breakout the filters admit (pure, no I/O)."""
        if len(candles) < self.min_candles:
            logger.warning(
                f"Not enough candles for level_breakout: {len(candles)} "
                f"of {self.min_candles} required"
            )
            self.signals = []
            return []

        levels = build_causal_levels(candles, self.rules)
        signals: list[Signal] = []
        for position, level in enumerate(levels):
            if level.break_index is None or level.break_direction is None:
                continue
            is_long = level.break_direction == UP
            signal = self._admit(
                candles, levels, position, level, level.break_index, is_long
            )
            if signal is not None:
                signals.append(signal)

        self.signals = signals
        return signals

    def _admit(
        self,
        candles: list[Candle],
        levels: list[CausalLevel],
        position: int,
        level: CausalLevel,
        break_index: int,
        is_long: bool,
    ) -> Signal | None:
        """Apply the filters known at the close of the breakout bar."""
        close = candles[break_index].close
        direction = 1.0 if is_long else -1.0

        # The breakout has already run away from the level: the next open would
        # be a chase, not a breakout entry.
        move = (close - level.price) / level.price * 100.0 * direction
        if move > self.gap_max_pct:
            return None

        cap: float | None = None
        for other_position, other in enumerate(levels):
            if other_position == position:
                continue
            if other.confirmed_index > break_index:
                continue
            if other.break_index is not None and other.break_index < break_index:
                continue
            distance = (other.price - close) / close * 100.0 * direction
            if abs(distance) <= self.counter_level_pct:
                return None
            if 0.0 < distance < self.take_percent:
                if cap is None:
                    cap = other.price
                elif is_long:
                    cap = min(cap, other.price)
                else:
                    cap = max(cap, other.price)

        pad = level.price * self.stop_bps / 10_000.0
        stop_price = level.price - pad if is_long else level.price + pad
        return Signal(
            timestamp=candles[break_index].open_time,
            candle_index=break_index,
            signal_type="BULLISH" if is_long else "BEARISH",
            price=close,
            metadata={
                "level_price": level.price,
                "level_kind": "high" if level.is_high else "low",
                "level_members": level.members,
                "confirm_index": level.confirmed_index,
                "stop_price": stop_price,
                "tp_percent": self.take_percent,
                "tp_cap": cap,
            },
        )

    def execute_live_trades(self, orchestrator, ticker: str, figi: str) -> list:
        """Blocked on purpose: the model is raw and has no positive verdict."""
        raise LiveNotSupportedError(
            "level_breakout is backtest only: the model is raw (ADR-054), the "
            "exits are rule based and the live path has no level stop. A run "
            "without a verdict is not a readiness for live."
        )
