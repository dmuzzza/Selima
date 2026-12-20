"""Level breakout: horizontal level broken by a body (ADR-054).

Raw strategy, backtest only: the model is still being shaped (levels, signals,
take profit, stop), there is no positive verdict and live trading is blocked.
"""

from .strategy import LevelBreakoutStrategy

__all__ = ["LevelBreakoutStrategy"]
