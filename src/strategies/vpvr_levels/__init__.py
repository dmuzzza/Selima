"""VPVR Levels: workspace strategy and its page (ADR-069).

Raw workspace, backtest and live share the inherited engine: only
`detect_signals()` belongs to the strategy and it has no rule yet.
"""

from .strategy import VpvrLevelsStrategy

__all__ = ["VpvrLevelsStrategy"]
