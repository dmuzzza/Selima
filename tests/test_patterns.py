"""Candlestick patterns: the rules of `out/candlestick_patterns_detection.md`."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.market_data.models import Candle
from src.visualization.patterns import (
    BEAR,
    BULL,
    NEUTRAL,
    Pattern,
    atr,
    find_patterns,
    is_non_trading_bar,
    sma,
    split_non_trading,
    summarize,
)

START = datetime(2026, 11, 1, 9, 0)


def bar(index: int, open_: float, close: float, high: float, low: float) -> Candle:
    return Candle(
        open_time=START + timedelta(hours=index),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1,
    )


def flat_background(count: int = 30) -> list[Candle]:
    """Body-less bars at 100 with a 2.0 range: ATR ~2, trend flat."""
    return [bar(i, 100.0, 100.0, 101.0, 99.0) for i in range(count)]


def falling_background(count: int = 30, step: float = 0.7) -> list[Candle]:
    candles = []
    price = 120.0
    for index in range(count):
        candles.append(bar(index, price, price - step, price + 1.0, price - step - 1.0))
        price -= step
    return candles


def rising_background(count: int = 30, step: float = 0.7) -> list[Candle]:
    candles = []
    price = 80.0
    for index in range(count):
        candles.append(bar(index, price, price + step, price + step + 1.0, price - 1.0))
        price += step
    return candles


def names(patterns: list[Pattern]) -> set[str]:
    return {item.name for item in patterns}


def test_atr_is_wilder_and_starts_after_a_full_window():
    candles = [bar(i, 100.0, 100.0, 101.0, 99.0) for i in range(5)]

    values = atr(candles, period=3)

    assert values[0] is None and values[1] is None
    assert values[2] == pytest.approx(2.0)
    assert values[3] == pytest.approx(2.0)


def test_sma_needs_a_full_window():
    values = sma([1.0, 2.0, 3.0, 4.0], period=2)

    assert values[0] is None
    assert values[1] == pytest.approx(1.5)
    assert values[3] == pytest.approx(3.5)


def test_hammer_after_a_falling_trend():
    candles = falling_background()
    candles.append(bar(30, 100.2, 100.6, 100.7, 97.0))

    found = find_patterns(candles)

    assert "hammer" in names(found)
    hammer = next(item for item in found if item.name == "hammer")
    assert hammer.indexes == (30,)
    assert hammer.direction == BULL


def test_dragonfly_doji_needs_no_trend():
    candles = flat_background()
    candles.append(bar(30, 100.0, 100.0, 100.3, 96.0))

    found = find_patterns(candles)

    assert "dragonfly_doji" in names(found)


def test_bullish_engulfing_spans_both_bars():
    candles = falling_background()
    candles.append(bar(30, 100.0, 98.0, 100.2, 97.8))
    candles.append(bar(31, 97.5, 101.0, 101.2, 97.4))

    found = find_patterns(candles)

    assert "bullish_engulfing" in names(found)
    engulfing = next(item for item in found if item.name == "bullish_engulfing")
    assert engulfing.indexes == (30, 31)
    assert engulfing.direction == BULL


def test_engulfing_without_the_trend_precondition_is_skipped():
    candles = flat_background()
    candles.append(bar(30, 100.0, 98.0, 100.2, 97.8))
    candles.append(bar(31, 97.5, 101.0, 101.2, 97.4))

    found = find_patterns(candles)

    assert "bullish_engulfing" not in names(found)


def test_morning_star_spans_three_bars():
    candles = falling_background()
    candles.append(bar(30, 104.0, 99.0, 104.2, 98.8))
    candles.append(bar(31, 98.5, 98.7, 98.9, 98.3))
    candles.append(bar(32, 99.5, 102.0, 102.2, 99.3))

    found = find_patterns(candles)

    assert "morning_star" in names(found)
    star = next(item for item in found if item.name == "morning_star")
    assert star.indexes == (30, 31, 32)


def test_three_white_soldiers():
    candles = flat_background()
    candles.append(bar(30, 100.0, 102.5, 102.6, 99.9))
    candles.append(bar(31, 101.5, 104.5, 104.6, 101.4))
    candles.append(bar(32, 103.5, 106.5, 106.6, 103.4))

    found = find_patterns(candles)

    assert "three_white_soldiers" in names(found)


def test_three_line_strike_covers_four_bars():
    candles = flat_background()
    candles.append(bar(30, 106.0, 104.0, 106.1, 103.9))
    candles.append(bar(31, 104.0, 102.0, 104.1, 101.9))
    candles.append(bar(32, 102.0, 100.0, 102.1, 99.9))
    candles.append(bar(33, 99.0, 106.5, 106.6, 98.9))

    found = find_patterns(candles)

    strike = next(
        (item for item in found if item.name == "bullish_three_line_strike"), None
    )
    assert strike is not None
    assert strike.indexes == (30, 31, 32, 33)


def test_rising_three_methods_covers_five_bars():
    candles = rising_background()
    candles.append(bar(30, 100.0, 104.0, 104.2, 99.8))
    candles.append(bar(31, 102.0, 102.4, 102.6, 101.8))
    candles.append(bar(32, 102.8, 102.3, 103.0, 102.0))
    candles.append(bar(33, 102.5, 102.9, 103.1, 102.2))
    candles.append(bar(34, 103.0, 105.5, 105.6, 102.9))

    found = find_patterns(candles)

    assert "rising_three_methods" in names(found)


def test_bearish_engulfing_after_a_rising_trend():
    candles = rising_background()
    candles.append(bar(30, 100.0, 102.0, 102.2, 99.8))
    candles.append(bar(31, 102.5, 99.0, 102.6, 98.8))

    found = find_patterns(candles)

    assert "bearish_engulfing" in names(found)
    assert next(item for item in found if item.name == "bearish_engulfing").direction == BEAR


def test_a_flat_bar_is_never_a_pattern():
    candles = [bar(i, 100.0, 100.0, 100.0, 100.0) for i in range(30)]

    assert find_patterns(candles) == []


def test_summarize_counts_formations_and_bars():
    patterns = [
        Pattern("bullish_engulfing", BULL, (1, 2)),
        Pattern("morning_star", BULL, (2, 3, 4)),
        Pattern("bearish_engulfing", BEAR, (5, 6)),
    ]

    assert summarize(patterns) == {
        "patterns": 3,
        "pattern_bars": 6,
        "bullish": 2,
        "bearish": 1,
    }


# ── non-trading bars: weekends and holidays (ADR-046) ──────────────────────


def test_weekend_bar_is_non_trading_by_the_session_weekday():
    saturday = Candle(
        open_time=datetime(2025, 3, 8, 10, 0),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1,
    )
    sunday = Candle(
        open_time=datetime(2025, 3, 9, 10, 0),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1,
    )
    monday = Candle(
        open_time=datetime(2025, 3, 10, 10, 0),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1,
    )
    assert is_non_trading_bar(saturday) is True
    assert is_non_trading_bar(sunday) is True
    assert is_non_trading_bar(monday) is False


def test_dealer_session_on_a_holiday_is_non_trading():
    """`candle_source = 2` marks the dealer session while the exchange is closed."""
    holiday = Candle(
        open_time=datetime(2025, 5, 1, 10, 0),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1,
        candle_source=2,
    )
    exchange = Candle(
        open_time=datetime(2025, 5, 1, 10, 0),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1,
        candle_source=1,
    )
    assert holiday.open_time.weekday() < 5
    assert is_non_trading_bar(holiday) is True
    assert is_non_trading_bar(exchange) is False


def test_split_drops_formations_that_touch_a_non_trading_bar():
    monday = datetime(2025, 3, 10, 10, 0)
    candles = [
        Candle(open_time=monday, open=100.0, high=102.0, low=99.0, close=101.0, volume=1),
        Candle(
            open_time=datetime(2025, 3, 8, 10, 0),  # Saturday session
            open=101.0,
            high=103.0,
            low=100.0,
            close=102.0,
            volume=1,
        ),
        Candle(
            open_time=monday + timedelta(days=1),
            open=102.0,
            high=104.0,
            low=101.0,
            close=103.0,
            volume=1,
        ),
    ]
    clean = Pattern(name="hammer", direction=BULL, indexes=(0,))
    touches = Pattern(name="doji", direction=NEUTRAL, indexes=(1,))
    spans = Pattern(name="morning_star", direction=BULL, indexes=(1, 2))

    kept, dropped = split_non_trading([clean, touches, spans], candles)

    assert kept == [clean]
    assert dropped == [touches, spans]


def test_split_keeps_everything_when_all_bars_are_trading():
    monday = datetime(2025, 3, 10, 10, 0)
    candles = [
        Candle(
            open_time=monday + timedelta(days=index),
            open=100.0,
            high=102.0,
            low=99.0,
            close=101.0,
            volume=1,
        )
        for index in range(3)
    ]
    items = [Pattern(name="hammer", direction=BULL, indexes=(0, 1, 2))]
    kept, dropped = split_non_trading(items, candles)
    assert kept == items
    assert dropped == []


def test_split_handles_an_empty_list():
    assert split_non_trading([], []) == ([], [])
