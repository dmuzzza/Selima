"""H2a: reversal after an abnormal hourly bar (ADR-038).

The signal is a wide down bar on a volume spike: forced sellers and stops push
the price below fair value, and the one who provides liquidity earns the
reversal premium over the next few hours.

Only `detect_signals()` is written here. Entry, exits, costs and PnL are the
shared engine: the exits come from the `by_rule` block in `config/tp_sl.json`
(`TimeStopExitRule`), so the backtest and the counter (`count_trades`) cannot
drift apart.

Backtest only (T2-28): `execute_live_trades` raises, because live has neither
the time exit nor the close-based stop, and the signal admission depends on the
trading calendar of the bars `t+1..t+3`.
"""

from __future__ import annotations

import logging
from datetime import date

from src.backtest.anomaly_reversal import (
    MSK,
    AnomalyRules,
    first_bar_indices,
    in_blocked_window,
    rolling_atr,
    rolling_median_volume,
)
from src.market_data.models import Candle
from src.strategies.base_strategy import BaseStrategy, Signal
from src.strategies.strategy_registry import register_strategy

from .config import get_config

logger = logging.getLogger(__name__)


class LiveNotSupportedError(RuntimeError):
    """Raised when a backtest-only strategy is asked to trade live."""


@register_strategy
class AnomalyReversalStrategy(BaseStrategy):
    """Long after a wide down bar on a volume spike, exit after a few bars."""

    code = "anomaly_reversal"
    name = "Anomaly Reversal (H2a)"
    description = (
        "Long after a wide down 1h bar on a volume spike; exit by time, "
        "stop by close (backtest only, ADR-038)"
    )

    def __init__(
        self, timeframe: str, config: dict | None = None, debug: bool = False
    ) -> None:
        super().__init__(timeframe, get_config(timeframe, config), debug)
        self.rules = AnomalyRules(
            atr_period=int(self.config["atr_period"]),
            atr_multiple=float(self.config["atr_multiple"]),
            volume_multiple=float(self.config["volume_multiple"]),
            volume_period=int(self.config["volume_period"]),
            hold_bars=int(self.config["hold_bars"]),
            sl_atr_multiple=float(self.config["sl_atr_multiple"]),
        )
        self.ex_dates = frozenset(
            date.fromisoformat(str(value)) for value in self.config.get("ex_dates") or []
        )
        if not self.ex_dates:
            # Not an error: a run without the calendar still produces trades, but
            # it is not the frozen rule set (ADR-038 п.7), so say so.
            logger.warning(
                "anomaly_reversal: no ex_dates in config; dividend ex-dates are "
                "not excluded and the trade set differs from the frozen rules"
            )

    @property
    def min_candles(self) -> int:
        """Indicators need `min_bars`, the admission window needs `hold_bars` more."""
        return self.rules.min_bars + self.rules.hold_bars

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        """Return every signal the frozen rules admit (pure, no I/O).

        The admission looks at the bars `t+1..t+3` for metadata only — the
        dealer-weekend marker, the session hours and the MSK date. No price of a
        future bar is used: the stop distance is `2.0 * ATR20_t`, known at the
        close of `t`, and the level is built from the actual entry price.
        """
        if len(candles) < self.min_candles:
            logger.warning(
                f"Not enough candles for anomaly_reversal: {len(candles)} "
                f"of {self.min_candles} required"
            )
            self.signals = []
            return []

        atr = rolling_atr(candles, self.rules.atr_period)
        median_volume = rolling_median_volume(candles, self.rules.volume_period)
        firsts = first_bar_indices(candles)
        signals: list[Signal] = []

        for index, candle in enumerate(candles):
            if index in firsts:
                continue
            atr_now = atr[index]
            volume_now = median_volume[index]
            if not atr_now or not volume_now:
                continue

            moment = candle.open_time.astimezone(MSK) if candle.open_time.tzinfo else candle.open_time
            if moment.hour not in self.rules.signal_hours:
                continue
            if in_blocked_window(moment, self.rules) or moment.date() in self.ex_dates:
                continue
            if candle.close >= candle.open:
                continue
            if candle.high - candle.low < self.rules.atr_multiple * atr_now:
                continue
            if candle.volume < self.rules.volume_multiple * volume_now:
                continue
            if not self._window_admitted(candles, index):
                continue

            signals.append(
                Signal(
                    timestamp=candle.open_time,
                    candle_index=index,
                    signal_type="BULLISH",
                    price=candle.close,
                    metadata={
                        "atr": atr_now,
                        "volume_ratio": candle.volume / volume_now,
                        "stop_offset": self.rules.sl_atr_multiple * atr_now,
                    },
                )
            )

        self.signals = signals
        return signals

    def _window_admitted(self, candles: list[Candle], index: int) -> bool:
        """Bars `t..t+3` must exist, stay in one main session and be exchange bars."""
        last = index + self.rules.hold_bars
        if last >= len(candles):
            return False
        window = candles[index : last + 1]
        if any(bar.candle_source == 2 for bar in window):
            return False
        moments = [
            bar.open_time.astimezone(MSK) if bar.open_time.tzinfo else bar.open_time
            for bar in window
        ]
        if any(moment.hour not in self.rules.session_hours for moment in moments):
            return False
        return len({moment.date() for moment in moments}) == 1

    def execute_live_trades(self, orchestrator, ticker: str, figi: str) -> list:
        """Blocked on purpose: live exits for H2a are not implemented (T2-28)."""
        raise LiveNotSupportedError(
            "anomaly_reversal is backtest only: live has no time exit and no "
            "close-based stop, and the signal admission needs the trading "
            "calendar of the bars t+1..t+3 (T2-28). A 'works' verdict is not a "
            "readiness for live."
        )
