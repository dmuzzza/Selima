"""VPVR Levels strategy (ADR-069).

The model is a workspace: the idea is volume-by-price levels (VPVR), but the
entry rule is not defined yet. Only `detect_signals()` is written here: entries,
exits and PnL belong to the shared engine, so the backtest and the live path
(`check_last_signal`, `execute_live_trades`) are the same code. A signal must
use only data known on its own bar (ADR-055): no rule may read an unconfirmed
bar.

Weekend bars are not part of the model: they are dropped before any window and
the entry fills only on a weekday bar (`entry_bar`), so a Friday signal enters
on the Monday open. The exit policy is a placeholder (`config/tp_sl.json`:
`by_rule` with `level_split_tp`), the numbers live in `config/vpvr_levels.json`.
"""

from __future__ import annotations

import logging

from src.market_data.models import Candle
from src.strategies.base_strategy import BaseStrategy, Signal
from src.strategies.strategy_registry import register_strategy

from .config import get_config

logger = logging.getLogger(__name__)


def is_weekend_bar(candle: Candle) -> bool:
    """A weekend session bar: weekday >= 5 in the stored MSK time (ADR-031)."""
    return candle.open_time.weekday() >= 5


@register_strategy
class VpvrLevelsStrategy(BaseStrategy):
    """VPVR volume-by-price levels: workspace, no entry rule yet."""

    code = "vpvr_levels"
    name = "VPVR Levels"
    description = (
        "Volume-by-price levels: workspace strategy, entry rule is not defined yet "
        "(ADR-069)"
    )

    def __init__(
        self, timeframe: str, config: dict | None = None, debug: bool = False
    ) -> None:
        super().__init__(timeframe, get_config(timeframe, config), debug)
        # Weekend sessions are not part of this model: the bars are dropped
        # before any window sees them, on the page and here (ADR-064, ADR-069).
        self.exclude_weekend = bool(self.config["exclude_weekend"])
        self.profile_window_bars = int(self.config["profile_window_bars"])

    @property
    def min_candles(self) -> int:
        """Warmup of the placeholder model: one profile window."""
        return self.profile_window_bars + 1

    def entry_bar(self, candle: Candle) -> bool:
        """Entries fill only on weekday bars: weekend bars are not part of the model."""
        if not self.exclude_weekend:
            return True
        return not is_weekend_bar(candle)

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        """No entry rule yet (ADR-069): the workspace returns no signals."""
        self.signals = []
        return self.signals
