"""Causality checks: a strategy decides with the bars it has, never with the future.

Two questions, both answerable without reading the strategy source:

* **Prefix invariance** — ``detect_signals(candles[:k])`` must equal the signals of
  the full run with ``candle_index < k``. A rule that peeks at bar ``i + 1`` or at a
  level confirmed later fails here: this is the T2-44 case, where a signal was built
  from the volume of the entry bar (a bar that is not closed yet when the decision
  is taken).
* **Execution causality** — a trade may open only on the bar after its signal, at
  that bar's open, and must close on or after the entry bar. A simulator that fills
  on the signal bar, or at a price the bar never offered, fails here.

The module is pure: no database, no clock, no files. The candle series comes from
the caller (``scripts/check_strategy.py`` reads the real bars from the database).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from src.market_data.models import Candle
from src.strategies.base_strategy import Signal, Trade

REL_TOL = 1e-9
ABS_TOL = 1e-12


class SignalSource(Protocol):
    """Anything that turns bars into signals (a strategy, or a test double)."""

    def detect_signals(self, candles: list[Candle]) -> list[Signal]: ...


class StrategyLike(SignalSource, Protocol):
    """A signal source that also simulates its own trades."""

    def execute_trades(self, candles: list[Candle]) -> list[Trade]: ...


class LiveSignalSource(SignalSource, Protocol):
    """A strategy that answers the live question: is the last closed bar a signal?"""

    def check_last_signal(self, candles: list[Candle]) -> Signal | None: ...


@dataclass(frozen=True)
class PrefixViolation:
    """A signal that changed when the series was cut (or extended) after it."""

    length: int
    candle_index: int
    reason: str

    def describe(self) -> str:
        return f"prefix[:{self.length}] bar {self.candle_index}: {self.reason}"


@dataclass(frozen=True)
class ExecutionViolation:
    """A trade that could not be filled the way it is recorded."""

    trade_id: int
    kind: str
    detail: str

    def describe(self) -> str:
        return f"trade #{self.trade_id}: {self.kind} — {self.detail}"


@dataclass(frozen=True)
class CausalityReport:
    """What the audit looked at and what it found."""

    lengths_checked: int
    signals: int
    trades: int
    prefix: tuple[PrefixViolation, ...] = ()
    execution: tuple[ExecutionViolation, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.prefix and not self.execution

    def describe(self) -> list[str]:
        lines = [
            f"causality: {self.signals} signals, {self.trades} trades, "
            f"{self.lengths_checked} prefixes checked — "
            + ("clean" if self.clean else "VIOLATIONS")
        ]
        lines.extend(item.describe() for item in self.prefix)
        lines.extend(item.describe() for item in self.execution)
        return lines


@dataclass(frozen=True)
class ParityViolation:
    """Live `check_last_signal` and backtest `detect_signals` disagree on a bar."""

    candle_index: int
    reason: str

    def describe(self) -> str:
        return f"live parity bar {self.candle_index}: {self.reason}"


def _values_match(left: object, right: object) -> bool:
    """Compare signal payloads, tolerating float noise but nothing else."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(float(left), float(right), rel_tol=REL_TOL, abs_tol=ABS_TOL)
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _values_match(left[key], right[key]) for key in left
        )
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(
            _values_match(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


def signals_match(left: Signal, right: Signal) -> bool:
    """Same bar, same direction, same price and metadata."""
    if left.candle_index != right.candle_index or left.signal_type != right.signal_type:
        return False
    if left.timestamp != right.timestamp:
        return False
    return _values_match(left.price, right.price) and _values_match(
        left.metadata or {}, right.metadata or {}
    )


def _difference(left: Signal, right: Signal) -> str:
    if left.signal_type != right.signal_type:
        return f"direction {left.signal_type} vs {right.signal_type}"
    if left.timestamp != right.timestamp:
        return f"timestamp {left.timestamp} vs {right.timestamp}"
    if not _values_match(left.price, right.price):
        return f"price {left.price} vs {right.price}"
    left_meta = left.metadata or {}
    right_meta = right.metadata or {}
    keys = sorted(set(left_meta) | set(right_meta))
    changed = [key for key in keys if not _values_match(left_meta.get(key), right_meta.get(key))]
    return "metadata differs: " + ", ".join(
        f"{key} {left_meta.get(key)!r} vs {right_meta.get(key)!r}" for key in changed
    )


def _group(signals: Sequence[Signal]) -> dict[int, list[Signal]]:
    grouped: dict[int, list[Signal]] = {}
    for item in signals:
        grouped.setdefault(item.candle_index, []).append(item)
    return grouped


def _min_candles(strategy: SignalSource) -> int:
    value = getattr(strategy, "min_candles", 2)
    return max(2, int(value))


def _prefix_violations(
    strategy: SignalSource,
    bars: list[Candle],
    full: list[Signal],
    lengths: Iterable[int] | None,
    limit: int,
) -> tuple[list[PrefixViolation], int]:
    start = _min_candles(strategy)
    candidates: Iterable[int]
    if lengths is None:
        candidates = range(start, len(bars) + 1)
    else:
        candidates = sorted({int(k) for k in lengths if start <= int(k) <= len(bars)})

    violations: list[PrefixViolation] = []
    checked = 0

    for length in candidates:
        checked += 1
        part = strategy.detect_signals(bars[:length])
        part_by_bar = _group(part)
        expected = _group([item for item in full if item.candle_index < length])

        for bar_index in sorted(set(part_by_bar) | set(expected)):
            got = part_by_bar.get(bar_index, [])
            want = expected.get(bar_index, [])
            if bar_index >= length:
                violations.append(
                    PrefixViolation(
                        length, bar_index, "signal on a bar beyond the prefix (future bar)"
                    )
                )
            elif len(got) != len(want):
                where = "only in the prefix" if got else "only in the full series"
                violations.append(
                    PrefixViolation(
                        length,
                        bar_index,
                        f"{len(got)} signal(s) in prefix[:{length}], "
                        f"{len(want)} in the full run — {where}",
                    )
                )
            else:
                for left, right in zip(got, want, strict=True):
                    if not signals_match(left, right):
                        violations.append(PrefixViolation(length, bar_index, _difference(left, right)))
            if len(violations) >= limit:
                return violations, checked

    return violations, checked


def prefix_invariance_violations(
    strategy: SignalSource,
    candles: Sequence[Candle],
    *,
    lengths: Iterable[int] | None = None,
    limit: int = 20,
) -> list[PrefixViolation]:
    """Signals that depend on bars after their own bar.

    ``lengths`` limits the prefixes to check (default: every length from
    ``min_candles`` to the full series); ``limit`` stops the audit early.
    """
    bars = list(candles)
    if not bars:
        return []
    full = strategy.detect_signals(bars)
    violations, _ = _prefix_violations(strategy, bars, full, lengths, limit)
    return violations


def infer_bar_duration(candles: Sequence[Candle]) -> timedelta | None:
    """Median step between neighbouring bars; None when there is nothing to measure."""
    steps = sorted(
        later.open_time - earlier.open_time
        for earlier, later in zip(candles, candles[1:], strict=False)
        if later.open_time > earlier.open_time
    )
    return steps[len(steps) // 2] if steps else None


def _strategy_bar_duration(strategy: object) -> timedelta | None:
    """The bar length a strategy stamps its exits with, when it exposes one."""
    method = getattr(strategy, "_bar_duration", None)
    if callable(method):
        value = method()
        if isinstance(value, timedelta):
            return value
    return None


def _entry_has_signal(
    signals: Sequence[Signal],
    signal_type: str,
    entry_index: int,
    bars: list[Candle],
    entry_bars: Callable[[Candle], bool] | None,
) -> bool:
    """True when a signal of this direction may be filled on `entry_index`.

    The plain rule is the bar right after the signal. When the strategy declares
    excluded bars (`entry_bars`, e.g. weekend sessions), an entry delayed over
    excluded bars only is allowed: the signal stays pending until the first
    allowed bar.
    """
    for item in signals:
        if item.signal_type != signal_type or item.candle_index >= entry_index:
            continue
        if item.candle_index == entry_index - 1:
            return True
        if entry_bars is None or not entry_bars(bars[entry_index]):
            continue
        if all(
            not entry_bars(bars[index])
            for index in range(item.candle_index + 1, entry_index)
        ):
            return True
    return False


def execution_violations(
    trades: Sequence[Trade],
    signals: Sequence[Signal],
    candles: Sequence[Candle],
    *,
    bar_duration: timedelta | None = None,
    entry_bars: Callable[[Candle], bool] | None = None,
) -> list[ExecutionViolation]:
    """Trades that could not be filled the way they are recorded (ADR-012).

    Entry is a market order on the open of the bar after the signal; the exit is
    stamped with the close of the bar that triggered it. `entry_bars` is the
    strategy hook: bars where an entry may be filled (None means every bar).
    """
    bars = list(candles)
    duration = bar_duration if bar_duration is not None else infer_bar_duration(bars)
    violations: list[ExecutionViolation] = []

    for trade in trades:
        if not 0 <= trade.entry_index < len(bars):
            violations.append(
                ExecutionViolation(
                    trade.trade_id, "entry_index_out_of_range", str(trade.entry_index)
                )
            )
            continue
        entry_bar = bars[trade.entry_index]
        if trade.entry_time != entry_bar.open_time:
            violations.append(
                ExecutionViolation(
                    trade.trade_id,
                    "entry_time_mismatch",
                    f"{trade.entry_time} vs bar open {entry_bar.open_time}",
                )
            )
        if trade.raw_entry_price is not None and not math.isclose(
            trade.raw_entry_price, entry_bar.open, rel_tol=REL_TOL, abs_tol=ABS_TOL
        ):
            violations.append(
                ExecutionViolation(
                    trade.trade_id,
                    "entry_price_not_open",
                    f"{trade.raw_entry_price} vs bar open {entry_bar.open}",
                )
            )
        if not _entry_has_signal(
            signals, trade.signal_type, trade.entry_index, bars, entry_bars
        ):
            violations.append(
                ExecutionViolation(
                    trade.trade_id,
                    "entry_without_prior_signal",
                    f"no {trade.signal_type} signal at bar {trade.entry_index - 1}",
                )
            )
        if trade.exit_index is None:
            continue
        if trade.exit_index < trade.entry_index:
            violations.append(
                ExecutionViolation(
                    trade.trade_id,
                    "exit_before_entry",
                    f"exit bar {trade.exit_index} < entry bar {trade.entry_index}",
                )
            )
        elif trade.exit_index >= len(bars):
            violations.append(
                ExecutionViolation(
                    trade.trade_id, "exit_index_out_of_range", str(trade.exit_index)
                )
            )
        elif trade.exit_time is not None and duration is not None:
            exit_bar = bars[trade.exit_index]
            allowed = (exit_bar.open_time, exit_bar.open_time + duration)
            if trade.exit_time not in allowed:
                violations.append(
                    ExecutionViolation(
                        trade.trade_id,
                        "exit_time_mismatch",
                        f"{trade.exit_time} is neither the open nor the close "
                        f"of bar {trade.exit_index} ({exit_bar.open_time})",
                    )
                )

    return violations


def live_parity_violations(
    strategy: LiveSignalSource,
    candles: Sequence[Candle],
    *,
    indices: Iterable[int] | None = None,
    limit: int = 20,
) -> list[ParityViolation]:
    """``check_last_signal(candles[:i + 1])`` must agree with ``detect_signals``.

    This is the live question: on the last closed bar the scheduler asks for one
    signal, and the answer has to be the same signal the backtest would see on
    bar ``i`` of the full series (T3-8). ``indices`` limits the scan to chosen
    bars (default: every bar from ``min_candles - 1`` to the end).
    """
    bars = list(candles)
    if not bars:
        return []
    start = max(0, _min_candles(strategy) - 1)
    scan = (
        range(start, len(bars))
        if indices is None
        else sorted({int(i) for i in indices if 0 <= int(i) < len(bars)})
    )

    violations: list[ParityViolation] = []
    for index in scan:
        prefix = bars[: index + 1]
        expected = [item for item in strategy.detect_signals(prefix) if item.candle_index == index]
        actual = strategy.check_last_signal(prefix)

        if not expected:
            if actual is not None:
                violations.append(
                    ParityViolation(index, f"unexpected {actual.signal_type} signal")
                )
        elif actual is None:
            violations.append(ParityViolation(index, "signal lost by check_last_signal"))
        elif len(expected) > 1:
            violations.append(
                ParityViolation(index, f"{len(expected)} signals on one bar, expected one")
            )
        elif not signals_match(actual, expected[0]):
            violations.append(ParityViolation(index, _difference(actual, expected[0])))
        if len(violations) >= limit:
            break

    return violations


def audit_causality(
    strategy: StrategyLike,
    candles: Sequence[Candle],
    *,
    lengths: Iterable[int] | None = None,
    limit: int = 20,
) -> CausalityReport:
    """Run both checks on one series: prefix invariance and execution causality."""
    bars = list(candles)
    if not bars:
        return CausalityReport(lengths_checked=0, signals=0, trades=0)
    signals = strategy.detect_signals(bars)
    prefix, checked = _prefix_violations(strategy, bars, signals, lengths, limit)
    duration = _strategy_bar_duration(strategy)
    if duration is None:
        duration = infer_bar_duration(bars)
    trades = strategy.execute_trades(bars)
    execution = execution_violations(
        trades,
        signals,
        bars,
        bar_duration=duration,
        entry_bars=getattr(strategy, "entry_bar", None),
    )
    return CausalityReport(
        lengths_checked=checked,
        signals=len(signals),
        trades=len(trades),
        prefix=tuple(prefix),
        execution=tuple(execution),
    )
