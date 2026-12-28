"""Trends Levels: workspace strategy and its page (ADR-064).

Raw workspace, backtest and live share the inherited engine: only
`detect_signals()` belongs to the strategy and it has no rule yet.
"""

from .strategy import TrendsLevelsStrategy

__all__ = ["TrendsLevelsStrategy"]
