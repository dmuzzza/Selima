"""Canary tests for the causality audit: the detector must fail on the cheaters.

Each "bad" source below reproduces a real look-ahead case (a signal built from the
next bar, from the entry bar's volume, from a global maximum) and each must be
caught by `prefix_invariance_violations`. The honest source must stay clean,
otherwise the audit is just noise.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from src.backtest.causality import (
    audit_causality,
    execution_violations,
    infer_bar_duration,
    live_parity_violations,
    prefix_invariance_violations,
)
from src.market_data.models import Candle
from src.strategies.base_strategy import Signal, Trade

START = datetime(2026, 1, 1, 10, 0)
HOUR = timedelta(hours=1)


def bars(count: int = 12) -> list[Candle]:
    """Rising series with a dip in the middle; volume grows with the bar index."""
    closes = [100.0 + index for index in range(count)]
    if count > 6:
        closes[5] = 103.0
        closes[6] = 102.0
    result: list[Candle] = []
    for index, close in enumerate(closes):
        previous = closes[index - 1] if index else close
        open_ = (previous + close) / 2.0
        result.append(
            Candle(
                open_time=START + HOUR * index,
                open=open_,
                high=max(open_, close) * 1.001,
                low=min(open_, close) * 0.999,
                close=close,
                volume=1000 + 100 * index,
            )
        )
    return result


def signal(index: int, kind: str = "BULLISH", price: float = 100.0) -> Signal:
    return Signal(
        timestamp=START + HOUR * index,
        candle_index=index,
        signal_type=kind,
        price=price,
    )


# ── canary sources ────────────────────────────────────────────────────────────


class HonestSource:
    """Signal on the bar that closes above the previous one."""

    min_candles = 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        return [
            signal(index, price=candles[index].close)
            for index in range(1, len(candles))
            if candles[index].close > candles[index - 1].close
        ]


class NextBarCloseSource:
    """Signal on bar i, decided by the close of bar i + 1 — the T2-44 mistake."""

    min_candles = 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        found: list[Signal] = []
        for index in range(len(candles) - 1):
            if candles[index + 1].close > candles[index].close:
                found.append(signal(index, price=candles[index].close))
        return found


class EntryBarVolumeSource:
    """Signal on bar i from the volume of the entry bar i + 1 (not closed yet)."""

    min_candles = 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        found: list[Signal] = []
        for index in range(len(candles) - 1):
            if candles[index + 1].volume > 1300:
                found.append(signal(index, price=candles[index].close))
        return found


class GlobalMaxSource:
    """Signal on the bar that is the maximum of the whole series."""

    min_candles = 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        if not candles:
            return []
        peak = max(item.close for item in candles)
        return [
            signal(index, price=item.close)
            for index, item in enumerate(candles)
            if item.close == peak
        ]


class FutureBarSource:
    """Returns a signal stamped on a bar that is not in the prefix."""

    min_candles = 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        return [signal(len(candles), price=100.0)]


# ── prefix invariance ─────────────────────────────────────────────────────────


def test_the_honest_source_is_clean() -> None:
    assert prefix_invariance_violations(HonestSource(), bars()) == []


def test_a_signal_from_the_next_bar_close_is_caught() -> None:
    violations = prefix_invariance_violations(NextBarCloseSource(), bars())
    assert violations
    assert any("full run" in item.reason for item in violations)
    assert all(item.length <= len(bars()) for item in violations)


def test_a_signal_from_the_entry_bar_volume_is_caught() -> None:
    violations = prefix_invariance_violations(EntryBarVolumeSource(), bars())
    assert violations
    assert {item.candle_index for item in violations}


def test_a_signal_from_the_global_maximum_is_caught() -> None:
    violations = prefix_invariance_violations(GlobalMaxSource(), bars())
    assert violations
    assert any(item.candle_index < len(bars()) - 1 for item in violations)


def test_a_signal_beyond_the_prefix_is_caught() -> None:
    violations = prefix_invariance_violations(FutureBarSource(), bars(4))
    assert violations
    assert all("beyond the prefix" in item.reason for item in violations)


def test_lengths_restrict_the_audit() -> None:
    source = NextBarCloseSource()
    assert prefix_invariance_violations(source, bars(), lengths=[len(bars())]) == []
    assert prefix_invariance_violations(source, bars(), lengths=[3])


def test_limit_stops_the_audit_early() -> None:
    violations = prefix_invariance_violations(NextBarCloseSource(), bars(), limit=2)
    assert len(violations) == 2


def test_min_candles_is_respected() -> None:
    source = HonestSource()
    source.min_candles = 6
    assert prefix_invariance_violations(source, bars(), lengths=[3]) == []
    assert prefix_invariance_violations(source, bars(), lengths=[6]) == []


def test_violation_describes_the_prefix_and_the_bar() -> None:
    violation = prefix_invariance_violations(NextBarCloseSource(), bars())[0]
    text = violation.describe()
    assert "prefix[:" in text
    assert f"bar {violation.candle_index}" in text


# ── live parity ───────────────────────────────────────────────────────────────


class HonestLiveSource(HonestSource):
    """`check_last_signal` returns the signal of the last closed bar."""

    def check_last_signal(self, candles: list[Candle]) -> Signal | None:
        last = len(candles) - 1
        for item in self.detect_signals(candles):
            if item.candle_index == last:
                return item
        return None


class BlindLiveSource(HonestSource):
    def check_last_signal(self, candles: list[Candle]) -> Signal | None:
        return None


class WrongDirectionLiveSource(HonestSource):
    def check_last_signal(self, candles: list[Candle]) -> Signal | None:
        last = len(candles) - 1
        for item in self.detect_signals(candles):
            if item.candle_index == last:
                return Signal(
                    timestamp=item.timestamp,
                    candle_index=item.candle_index,
                    signal_type="BEARISH",
                    price=item.price,
                )
        return None


class PhantomLiveSource(HonestSource):
    """Always reports a signal, even on a bar where the strategy has none."""

    def check_last_signal(self, candles: list[Candle]) -> Signal | None:
        last = len(candles) - 1
        return signal(last, price=candles[last].close)


def test_live_parity_is_clean_when_the_last_bar_is_the_same_signal() -> None:
    assert live_parity_violations(HonestLiveSource(), bars()) == []


def test_live_parity_catches_a_lost_signal() -> None:
    violations = live_parity_violations(BlindLiveSource(), bars())
    assert violations
    assert all("signal lost" in item.reason for item in violations)


def test_live_parity_catches_a_wrong_direction() -> None:
    violations = live_parity_violations(WrongDirectionLiveSource(), bars())
    assert violations
    assert all("direction" in item.reason for item in violations)


def test_live_parity_catches_a_signal_on_a_bar_without_one() -> None:
    violations = live_parity_violations(PhantomLiveSource(), bars())
    assert violations
    assert any("unexpected" in item.reason for item in violations)


def test_live_parity_indices_restrict_the_scan() -> None:
    violations = live_parity_violations(BlindLiveSource(), bars(), indices=[1, 2])
    assert {item.candle_index for item in violations} == {1, 2}


# ── execution causality ───────────────────────────────────────────────────────


def trade(
    entry_index: int = 2,
    exit_index: int | None = 4,
    **overrides: object,
) -> Trade:
    entry_bar = bars()[entry_index]
    exit_bar = bars()[exit_index] if exit_index is not None else None
    payload: dict[str, object] = {
        "trade_id": 1,
        "entry_time": entry_bar.open_time,
        "entry_index": entry_index,
        "entry_price": entry_bar.open,
        "signal_type": "BULLISH",
        "tp_level": 200.0,
        "sl_level": 50.0,
        "quantity": 1000.0,
        "raw_entry_price": entry_bar.open,
        "exit_index": exit_index,
        "exit_time": None if exit_bar is None else exit_bar.open_time + HOUR,
        "exit_price": 0.0 if exit_bar is None else exit_bar.close,
        "exit_type": None if exit_bar is None else "TP",
        "exit_reason": None if exit_bar is None else "TP",
    }
    payload.update(overrides)
    return Trade(**payload)  # type: ignore[arg-type]


def test_an_honest_trade_is_clean() -> None:
    assert execution_violations([trade()], [signal(1)], bars()) == []


def test_an_entry_on_the_signal_bar_is_caught() -> None:
    violations = execution_violations([trade(entry_index=2)], [signal(2)], bars())
    assert [item.kind for item in violations] == ["entry_without_prior_signal"]


def test_an_entry_at_a_price_the_bar_never_offered_is_caught() -> None:
    bad = trade(raw_entry_price=999.0)
    violations = execution_violations([bad], [signal(1)], bars(), bar_duration=HOUR)
    assert [item.kind for item in violations] == ["entry_price_not_open"]


def test_an_entry_time_off_the_bar_open_is_caught() -> None:
    bad = trade(entry_time=START + HOUR * 2 + timedelta(minutes=30))
    violations = execution_violations([bad], [signal(1)], bars())
    assert [item.kind for item in violations] == ["entry_time_mismatch"]


def test_an_exit_before_the_entry_is_caught() -> None:
    bad = trade(entry_index=4, exit_index=2)
    violations = execution_violations([bad], [signal(3)], bars())
    assert [item.kind for item in violations] == ["exit_before_entry"]


def test_an_exit_time_off_the_exit_bar_is_caught() -> None:
    bad = trade(exit_time=START + HOUR * 4 + timedelta(minutes=10))
    violations = execution_violations([bad], [signal(1)], bars())
    assert [item.kind for item in violations] == ["exit_time_mismatch"]


def test_an_open_trade_has_no_exit_to_check() -> None:
    assert execution_violations([trade(exit_index=None)], [signal(1)], bars()) == []


def test_bar_duration_is_the_median_step() -> None:
    assert infer_bar_duration(bars()) == HOUR
    assert infer_bar_duration(bars(1)) is None


def test_violation_describes_the_trade_and_the_kind() -> None:
    violation = execution_violations([trade(entry_index=2)], [signal(2)], bars())[0]
    assert violation.describe().startswith("trade #1: entry_without_prior_signal")


# ── the whole audit ───────────────────────────────────────────────────────────


class SloppyStrategy:
    """Signals look ahead and the simulated trade enters on the signal bar."""

    min_candles = 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        return NextBarCloseSource().detect_signals(candles)

    def execute_trades(self, candles: list[Candle]) -> list[Trade]:
        found = self.detect_signals(candles)
        if not found:
            return []
        first = found[0]
        return [trade(entry_index=first.candle_index, exit_index=None)]


def test_the_audit_reports_both_kinds_of_violation() -> None:
    report = audit_causality(SloppyStrategy(), bars())
    assert not report.clean
    assert report.prefix
    assert report.execution
    lines = report.describe()
    assert lines[0].startswith("causality:")
    assert "VIOLATIONS" in lines[0]
    assert len(lines) == 1 + len(report.prefix) + len(report.execution)


def test_the_audit_is_clean_on_an_honest_strategy() -> None:
    class HonestStrategy(HonestSource):
        def execute_trades(self, candles: list[Candle]) -> list[Trade]:
            found = self.detect_signals(candles)
            if not found:
                return []
            entry = found[0].candle_index + 1
            if entry >= len(candles):
                return []
            return [trade(entry_index=entry, exit_index=None)]

    report = audit_causality(HonestStrategy(), bars())
    assert report.clean
    assert report.signals > 0
    assert report.trades == 1
    assert report.lengths_checked == len(bars()) - 1


def test_the_strategy_bar_length_is_used_for_exit_time() -> None:
    """A 4h strategy stamps the exit with open + 4h even on hourly fixture bars."""

    class FourHourStrategy(HonestSource):
        def _bar_duration(self) -> timedelta:
            return timedelta(hours=4)

        def execute_trades(self, candles: list[Candle]) -> list[Trade]:
            entry = self.detect_signals(candles)[0].candle_index + 1
            return [
                trade(
                    entry_index=entry,
                    exit_index=entry + 1,
                    exit_time=candles[entry + 1].open_time + timedelta(hours=4),
                )
            ]

    report = audit_causality(FourHourStrategy(), bars())
    assert report.clean


def test_the_audit_on_an_empty_series_is_empty() -> None:
    report = audit_causality(SloppyStrategy(), [])
    assert report.clean
    assert report.lengths_checked == 0
