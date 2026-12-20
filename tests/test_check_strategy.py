"""scripts/check_strategy.py: sampling and the three-part slice check (no database)."""

from __future__ import annotations

from datetime import datetime, timedelta

from scripts.check_strategy import check_slice, sample_indices, sample_lengths
from src.market_data.models import Candle
from src.strategies.base_strategy import Signal

START = datetime(2026, 1, 1, 10, 0)
HOUR = timedelta(hours=1)


def bars(count: int = 12) -> list[Candle]:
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


class HonestStrategy:
    min_candles = 2

    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        return [
            Signal(
                timestamp=candles[index].open_time,
                candle_index=index,
                signal_type="BULLISH",
                price=candles[index].close,
            )
            for index in range(1, len(candles))
            if candles[index].close > candles[index - 1].close
        ]

    def check_last_signal(self, candles: list[Candle]) -> Signal | None:
        last = len(candles) - 1
        for item in self.detect_signals(candles):
            if item.candle_index == last:
                return item
        return None

    def execute_trades(self, candles: list[Candle]) -> list:
        return []


class FuturePeekingStrategy(HonestStrategy):
    def detect_signals(self, candles: list[Candle]) -> list[Signal]:
        found: list[Signal] = []
        for index in range(len(candles) - 1):
            if candles[index + 1].close > candles[index].close:
                found.append(
                    Signal(
                        timestamp=candles[index].open_time,
                        candle_index=index,
                        signal_type="BULLISH",
                        price=candles[index].close,
                    )
                )
        return found


# ── sampling ──────────────────────────────────────────────────────────────────


def test_sample_lengths_covers_the_range() -> None:
    assert sample_lengths(2, 10, 0) == list(range(2, 11))
    assert sample_lengths(2, 10, 1) == [10]
    assert sample_lengths(2, 10, 3) == [2, 6, 10]
    assert sample_lengths(5, 4, 3) == []


def test_sample_indices_covers_the_range() -> None:
    assert sample_indices(1, 5, 0) == [1, 2, 3, 4]
    assert sample_indices(1, 5, 1) == [4]
    assert sample_indices(1, 5, 4) == [1, 2, 3, 4]
    assert sample_indices(3, 3, 5) == []


# ── the slice check ───────────────────────────────────────────────────────────


def test_an_honest_strategy_is_clean_on_all_three_checks() -> None:
    result = check_slice(HonestStrategy(), bars(), ticker="SBER", timeframe="4h")
    assert result.clean
    assert result.signals > 0
    assert result.prefixes_checked == 11
    assert result.parity_checked == 11
    assert result.describe()[0].startswith("SBER 4h:")


def test_a_peeking_strategy_fails_the_prefix_check() -> None:
    result = check_slice(FuturePeekingStrategy(), bars(), prefixes=0, parity=0)
    assert not result.clean
    assert result.prefix
    assert not result.parity
    assert "VIOLATIONS" in result.describe()[0]


def test_a_strategy_without_check_last_signal_skips_the_parity_check() -> None:
    class NoLive:
        min_candles = 2

        def detect_signals(self, candles: list[Candle]) -> list[Signal]:
            return HonestStrategy().detect_signals(candles)

        def execute_trades(self, candles: list[Candle]) -> list:
            return []

    result = check_slice(NoLive(), bars())
    assert result.parity == []
    assert result.parity_checked == 0
    assert result.clean


def test_an_empty_slice_is_clean() -> None:
    result = check_slice(HonestStrategy(), [])
    assert result.clean
    assert result.bars == 0
