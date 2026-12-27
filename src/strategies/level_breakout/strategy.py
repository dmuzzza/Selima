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
from dataclasses import dataclass

from src.backtest.level_breakout import (
    CausalLevel,
    CausalZone,
    LevelRules,
    build_causal_structure,
)
from src.market_data.models import Candle
from src.strategies.base_strategy import BaseStrategy, Signal
from src.strategies.strategy_registry import register_strategy
from src.visualization.situation import UP

from .config import get_config

logger = logging.getLogger(__name__)


class LiveNotSupportedError(RuntimeError):
    """Raised when a raw, backtest-only strategy is asked to trade live."""


@dataclass(frozen=True)
class _Band:
    """One tradable band: a single level or a zone of close levels (ADR-057).

    A single level is a band of zero width, so the filters, the stop and the
    take profit are written once for both cases.
    """

    lo: float
    hi: float
    is_high: bool
    members: int
    confirmed_index: int
    break_index: int | None
    break_direction: str | None
    zone_index: int | None

    @property
    def broken(self) -> bool:
        return self.break_index is not None and self.break_direction is not None

    def boundary(self, is_long: bool) -> float:
        """The boundary the breakout runs into: `hi` upward, `lo` downward."""
        return self.hi if is_long else self.lo

    def near_edge(self, is_long: bool) -> float:
        """The edge a price approaching from the other side meets first."""
        return self.lo if is_long else self.hi


def _bands(levels: list[CausalLevel], zones: list[CausalZone]) -> list[_Band]:
    """Zones and the levels left outside them, each as one instrument."""
    bands = [
        _Band(
            lo=zone.lo,
            hi=zone.hi,
            is_high=zone.is_high,
            members=zone.members,
            confirmed_index=zone.confirmed_index,
            break_index=zone.break_index,
            break_direction=zone.break_direction,
            zone_index=index,
        )
        for index, zone in enumerate(zones)
    ]
    bands.extend(
        _Band(
            lo=level.price,
            hi=level.price,
            is_high=level.is_high,
            members=level.members,
            confirmed_index=level.confirmed_index,
            break_index=level.break_index,
            break_direction=level.break_direction,
            zone_index=None,
        )
        for level in levels
        if level.zone_index is None
    )
    return bands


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
        # Split takes (ADR-058): the position goes out in equal parts, each with
        # its own take at an equal step of the target.
        self.tp_parts = int(self.config.get("tp_parts", 1))
        self.stop_lock_pct = float(self.config.get("stop_lock_pct", 0.0))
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

        levels, zones = build_causal_structure(candles, self.rules)
        bands = _bands(levels, zones)
        signals: list[Signal] = []
        for position, band in enumerate(bands):
            if not band.broken:
                continue
            assert band.break_index is not None
            is_long = band.break_direction == UP
            signal = self._admit(
                candles, bands, position, band, band.break_index, is_long
            )
            if signal is not None:
                signals.append(signal)

        signals.sort(key=lambda item: item.candle_index)
        self.signals = signals
        return signals

    def _admit(
        self,
        candles: list[Candle],
        bands: list[_Band],
        position: int,
        band: _Band,
        break_index: int,
        is_long: bool,
    ) -> Signal | None:
        """Apply the filters known at the close of the breakout bar."""
        close = candles[break_index].close
        direction = 1.0 if is_long else -1.0

        # The breakout has already run away from the broken boundary: the next
        # open would be a chase, not a breakout entry.
        boundary = band.boundary(is_long)
        move = (close - boundary) / boundary * 100.0 * direction
        if move > self.gap_max_pct:
            return None

        cap: float | None = None
        for other_position, other in enumerate(bands):
            if other_position == position:
                continue
            if other.confirmed_index > break_index:
                continue
            if other.break_index is not None and other.break_index < break_index:
                continue
            edge = other.near_edge(is_long)
            distance = (edge - close) / close * 100.0 * direction
            if abs(distance) <= self.counter_level_pct:
                return None
            if 0.0 < distance < self.take_percent:
                if cap is None:
                    cap = edge
                elif is_long:
                    cap = min(cap, edge)
                else:
                    cap = max(cap, edge)

        # A zone is one instrument: the stop sits behind its far boundary.
        stop_side = band.lo if is_long else band.hi
        pad = stop_side * self.stop_bps / 10_000.0
        stop_price = stop_side - pad if is_long else stop_side + pad
        metadata: dict[str, object] = {
            "level_price": boundary,
            "level_kind": "high" if band.is_high else "low",
            "level_members": band.members,
            "confirm_index": band.confirmed_index,
            "stop_price": stop_price,
            "tp_percent": self.take_percent,
            "tp_cap": cap,
            # The take ladder and the stop lock after the second take: both are
            # known at the signal close, so the exit rule needs no future data.
            "tp_percents": [
                round(self.take_percent * (step + 1) / self.tp_parts, 6)
                for step in range(self.tp_parts)
            ],
            "stop_lock_pct": self.stop_lock_pct,
        }
        if band.zone_index is not None:
            metadata["zone_index"] = band.zone_index
            metadata["zone_lo"] = band.lo
            metadata["zone_hi"] = band.hi
        return Signal(
            timestamp=candles[break_index].open_time,
            candle_index=break_index,
            signal_type="BULLISH" if is_long else "BEARISH",
            price=close,
            metadata=metadata,
        )

    def execute_live_trades(self, orchestrator, ticker: str, figi: str) -> list:
        """Blocked on purpose: the model is raw and has no positive verdict."""
        raise LiveNotSupportedError(
            "level_breakout is backtest only: the model is raw (ADR-054), the "
            "exits are rule based and the live path has no level stop. A run "
            "without a verdict is not a readiness for live."
        )
