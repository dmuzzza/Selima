"""Causal indicator series for the Trends Levels report (ADR-067).

Every value at bar `i` depends on bars `0..i` only: the report reads the value
on the break bar (the bar whose close makes the signal), never a later one.

- `ema_series` — EMA with the SMA seed on the `period`-th bar;
- `rsi_series` — Wilder RSI (the classic 14-period smoothing);
- `macd_series` — EMA(fast) - EMA(slow), signal line and histogram;
- `volume_ratio` — the bar volume over the mean of the previous `window` bars.
"""

from __future__ import annotations

from collections.abc import Sequence

DEFAULT_EMA_FAST = 12
DEFAULT_EMA_SLOW = 26
DEFAULT_MACD_SIGNAL = 9
DEFAULT_RSI_PERIOD = 14
DEFAULT_VOLUME_WINDOW = 20


def ema_series(values: Sequence[float], period: int) -> list[float | None]:
    """Exponential moving average; None until `period` bars are available."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    seed = sum(values[:period]) / period
    result[period - 1] = seed
    alpha = 2.0 / (period + 1)
    previous = seed
    for index in range(period, len(values)):
        previous = alpha * values[index] + (1.0 - alpha) * previous
        result[index] = previous
    return result


def rsi_series(values: Sequence[float], period: int = DEFAULT_RSI_PERIOD) -> list[float | None]:
    """Wilder RSI; None until `period` price changes are available."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    result: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return result
    gains = 0.0
    losses = 0.0
    for index in range(1, period + 1):
        change = values[index] - values[index - 1]
        gains += max(change, 0.0)
        losses += max(-change, 0.0)
    average_gain = gains / period
    average_loss = losses / period
    result[period] = _rsi_value(average_gain, average_loss)
    for index in range(period + 1, len(values)):
        change = values[index] - values[index - 1]
        average_gain = (average_gain * (period - 1) + max(change, 0.0)) / period
        average_loss = (average_loss * (period - 1) + max(-change, 0.0)) / period
        result[index] = _rsi_value(average_gain, average_loss)
    return result


def _rsi_value(average_gain: float, average_loss: float) -> float:
    if average_loss == 0.0:
        return 100.0 if average_gain > 0.0 else 50.0
    return 100.0 - 100.0 / (1.0 + average_gain / average_loss)


def macd_series(
    values: Sequence[float],
    *,
    fast: int = DEFAULT_EMA_FAST,
    slow: int = DEFAULT_EMA_SLOW,
    signal: int = DEFAULT_MACD_SIGNAL,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """MACD line, signal line and histogram; None until the EMA is defined."""
    if fast >= slow:
        raise ValueError(f"fast {fast} must be below slow {slow}")
    fast_ema = ema_series(values, fast)
    slow_ema = ema_series(values, slow)
    macd: list[float | None] = [
        None if left is None or right is None else left - right
        for left, right in zip(fast_ema, slow_ema, strict=True)
    ]
    signal_line: list[float | None] = [None] * len(values)
    defined = [index for index, value in enumerate(macd) if value is not None]
    if defined:
        packed_values: list[float] = []
        for index in defined:
            value = macd[index]
            if value is not None:
                packed_values.append(value)
        smoothed = ema_series(packed_values, signal)
        for offset, index in enumerate(defined):
            signal_line[index] = smoothed[offset]
    histogram: list[float | None] = [
        None if line is None or base is None else line - base
        for line, base in zip(macd, signal_line, strict=True)
    ]
    return macd, signal_line, histogram


def volume_ratio(
    volumes: Sequence[float], index: int, window: int = DEFAULT_VOLUME_WINDOW
) -> float | None:
    """Bar volume over the mean of the `window` bars before it; None if no base."""
    if window < 1:
        raise ValueError(f"window must be >= 1, got {window}")
    if index < window or index >= len(volumes):
        return None
    base = volumes[index - window : index]
    mean = sum(base) / window
    if mean <= 0:
        return None
    return volumes[index] / mean
