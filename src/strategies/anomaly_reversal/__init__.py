"""H2a: reversal after an abnormal hourly bar (ADR-038).

Backtest only. The live path is blocked on purpose: the exits (time exit at the
close of `t+3`, stop decided by the close and filled at the next open) do not
exist in `TradingOrchestrator`, and the admission of a signal depends on the
trading calendar for the bars `t+1..t+3` (T2-28, T2-23). A `works` verdict is
not a readiness for live.
"""

from .strategy import AnomalyReversalStrategy

__all__ = ["AnomalyReversalStrategy"]
