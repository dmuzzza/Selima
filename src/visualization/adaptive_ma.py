"""Deadband moving average: a baseline MA plus a volatility-controlled line.

The idea under test: the raw moving average is noisy, so a line that only reacts
to *large* steps would show calm zones and sharp breaks instead of a smooth
curve. The rule is a deadband on the step between the current average and the
line already drawn:

- if the step is within `threshold_pct`, the new value is damped;
- if the step is larger, the raw average passes through unchanged.

Two dampings are implemented because the source idea does not fix which one is
meant; both are shown on the chart so the choice can be made by looking:

- `pairwise`  — `(previous line + current MA) / 2`, a two-point average;
- `cumulative` — the running mean of every average inside the current calm
  stretch, which lags more and reacts only at a break.

Both are causal: the value at bar `i` depends on bars `<= i` only. That is the
project rule for anything that may later reach `detect_signals()` (ADR-028,
ADR-039): a filter that peeks ahead cannot be reproduced in live trading.
"""

from __future__ import annotations

from collections.abc import Sequence

#: Damping modes understood by `deadband_ma`.
MODES = ("pairwise", "cumulative")


def sma(values: Sequence[float | None], period: int) -> list[float | None]:
    """Simple moving average; the first `period - 1` entries are `None`.

    `None` inputs are treated as missing: a window containing one yields `None`,
    so a gap in the series does not silently become a zero.
    """
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")

    result: list[float | None] = []
    for index in range(len(values)):
        if index + 1 < period:
            result.append(None)
            continue
        window = values[index + 1 - period : index + 1]
        if any(value is None for value in window):
            result.append(None)
            continue
        result.append(sum(window) / period)  # type: ignore[arg-type]
    return result


def ema(values: Sequence[float], period: int) -> list[float | None]:
    """Exponential moving average, seeded with the first SMA window.

    The first `period - 1` entries are `None`. Seeding with the SMA of the first
    window is the convention every charting package uses, so the line matches a
    terminal: a bare first-value seed would drift for dozens of bars.

    Causal like `sma`: the value at bar `i` depends on bars `<= i` only.
    """
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")

    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result

    seed = sum(values[:period]) / period
    result[period - 1] = seed
    alpha = 2.0 / (period + 1)
    previous = seed
    for index in range(period, len(values)):
        previous = values[index] * alpha + previous * (1.0 - alpha)
        result[index] = previous
    return result


def _step_ratio(previous: float, current: float) -> float:
    """Relative step; a zero or negative reference makes any move a break."""
    if previous <= 0:
        return float("inf")
    return abs(current - previous) / previous


def deadband_ma(
    values: Sequence[float],
    period: int,
    threshold_pct: float,
    *,
    mode: str = "pairwise",
) -> list[float | None]:
    """Baseline MA with a deadband on its step, computed causally.

    Args:
        values: the close series, oldest first.
        period: MA window.
        threshold_pct: the deadband width in percent of the previous line value
            (`1.0` means 1%).
        mode: `pairwise` or `cumulative`.

    Returns:
        One value per input bar; `None` during the MA warmup.

    Raises:
        ValueError: unknown mode or a non-positive threshold.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}, expected one of {MODES}")
    if threshold_pct <= 0:
        raise ValueError(f"threshold_pct must be positive, got {threshold_pct}")

    average = sma(values, period)
    threshold = threshold_pct / 100.0
    line: list[float | None] = [None] * len(average)

    running_sum = 0.0
    running_count = 0
    previous: float | None = None

    for index, current in enumerate(average):
        if current is None:
            line[index] = None
            previous = None
            running_sum, running_count = 0.0, 0
            continue
        if previous is None:
            line[index] = current
            previous = current
            running_sum, running_count = current, 1
            continue

        if _step_ratio(previous, current) <= threshold:
            if mode == "pairwise":
                damped = (previous + current) / 2.0
            else:
                running_sum += current
                running_count += 1
                damped = running_sum / running_count
        else:
            damped = current
            running_sum, running_count = current, 1

        line[index] = damped
        previous = damped

    return line
