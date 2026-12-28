"""Trends Levels strategy workspace (ADR-064).

The strategy is being shaped: the causal extrema are in place, the entry rule
and the exits are not defined yet, so `detect_signals()` returns no signals.

Only `detect_signals()` is written here: entries, exits and PnL belong to the
shared engine, so the backtest and the live path (`check_last_signal`,
`execute_live_trades`) are the same code. A signal may use only the extrema
confirmed on its own bar (`CausalExtremum.known_at`): the right window of an
extremum closes `window` bars after it, and a rule that reads an unconfirmed
one would look into the future (ADR-055).
"""

from __future__ import annotations

import logging

from src.market_data.models import Candle
from src.strategies.base_strategy import BaseStrategy, Signal
from src.strategies.strategy_registry import register_strategy

from .config import get_config
from .extrema import without_weekend

logger = logging.getLogger(__name__)


@register_strategy
class TrendsLevelsStrategy(BaseStrategy):
    """Body extrema as the base of the model; the entry rule is not set yet."""

    code = "trends_levels"
    name = "Trends Levels"
    description = (
        "Causal body extrema of the timeframe; entry and exit rules are not "
        "defined yet (workspace, ADR-064)"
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

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        """No entry rule yet: the workspace only confirms the extrema.

        The series is taken without weekend bars first: the same filter the
        page uses, so a rule built on the extrema later sees the same bars on
        both paths. `without_weekend` keeps the original index of every kept bar.
        """
        if self.exclude_weekend:
            candles, _ = without_weekend(candles)
        self.signals = []
        return []
