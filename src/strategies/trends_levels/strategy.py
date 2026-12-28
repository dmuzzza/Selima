"""Trends Levels strategy (ADR-064, ADR-067).

The model: causal body extrema (major scale), trend lines between same-kind
extrema, one dashed extension per second extremum, and an entry on the break of
that extension (ADR-065, `signals.py`). Weekend bars are not part of the model:
they are dropped before any window and the entry fills only on a weekday bar
(`entry_bar`), so a Friday break enters on the Monday open.

Only `detect_signals()` is written here: entries, exits and PnL belong to the
shared engine, so the backtest and the live path (`check_last_signal`,
`execute_live_trades`) are the same code. A signal uses only extrema confirmed
on its own bar: a rule that reads an unconfirmed one would look into the future
(ADR-055). The signal bar is the break bar; the simulator fills on the open of
the next allowed bar, never on the close of the signal bar.

The exit rule is still a placeholder (`config/tp_sl.json`: `time_stop` for 30
bars, the stop is the distance from the break close to the broken line): the
report of `analysis.py` studies the direction after the entry, the exit policy
is a separate decision.
"""

from __future__ import annotations

import logging

from src.market_data.models import Candle
from src.strategies.base_strategy import BaseStrategy, Signal
from src.strategies.strategy_registry import register_strategy

from .config import get_config
from .extrema import is_weekend_bar, without_weekend
from .signals import scan_signals

logger = logging.getLogger(__name__)


@register_strategy
class TrendsLevelsStrategy(BaseStrategy):
    """Break of a dashed trend line, one signal per bar, entries on weekdays."""

    code = "trends_levels"
    name = "Trends Levels"
    description = (
        "Causal body extrema, trend lines between same-kind extrema and an entry "
        "on the break of the dashed extension (ADR-067)"
    )

    def __init__(
        self, timeframe: str, config: dict | None = None, debug: bool = False
    ) -> None:
        super().__init__(timeframe, get_config(timeframe, config), debug)
        self.window = int(self.config["window"])
        self.min_move_pct = float(self.config["min_move_pct"])
        # Weekend sessions are not part of this model: the bars are dropped
        # before any window sees them, on the page and here (ADR-064).
        self.exclude_weekend = bool(self.config["exclude_weekend"])

    @property
    def min_candles(self) -> int:
        """An extremum needs `window` bars on each side plus one confirmed bar."""
        return 2 * self.window + 2

    def entry_bar(self, candle: Candle) -> bool:
        """Entries fill only on weekday bars: weekend bars are not part of the model."""
        if not self.exclude_weekend:
            return True
        return not is_weekend_bar(candle)

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        """A signal on the bar where a dashed extension is broken (ADR-067).

        The series is taken without weekend bars first: the same filter the page
        uses. `without_weekend` keeps the original index of every kept bar, so a
        signal points at the break bar of the series the simulator receives.
        """
        if self.exclude_weekend:
            kept, index_map = without_weekend(candles)
        else:
            kept, index_map = list(candles), list(range(len(candles)))
        scan = scan_signals(kept, self.config, timeframe=self.timeframe)
        signals: list[Signal] = []
        for item in scan.signals:
            bar = kept[item.break_index]
            stop_offset = abs(item.close - item.line_price)
            signals.append(
                Signal(
                    timestamp=bar.open_time,
                    candle_index=index_map[item.break_index],
                    signal_type=item.direction,
                    price=item.close,
                    metadata={
                        "line_kind": item.kind,
                        "line_price": item.line_price,
                        "angle_deg": round(item.angle_deg, 2),
                        "sources": item.sources,
                        "lines": [
                            {
                                "kind": line.kind,
                                "angle_deg": line.angle_deg,
                                "line_price": line.line_price,
                                "sources": line.sources,
                                "second_index": line.second_index,
                            }
                            for line in item.lines
                        ],
                        # Distance from the break close to the broken line: the
                        # placeholder time-stop rule builds its stop from it.
                        "stop_offset": round(max(stop_offset, 1e-6), 4),
                    },
                )
            )
        self.signals = signals
        return signals
