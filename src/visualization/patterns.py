"""Candlestick patterns from `out/candlestick_patterns_detection.md` (ADR-045).

The rules are a direct transcription of the specification: ATR(14) by Wilder
taken from the *previous* bar (no look-ahead), a trend precondition measured on
the bar before the first candle of the pattern, and the classic one-, two-,
three-, four- and five-candle shapes.

The module is pure: no database, no network, no clock. It returns the bars each
pattern occupies so the page can highlight whole formations, not just the
trigger candle.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from src.market_data.models import Candle

BULL = "bull"
BEAR = "bear"
NEUTRAL = "neutral"

UP = "up"
DOWN = "down"
FLAT = "flat"

#: Defaults from the specification, section 7.
ATR_PERIOD = 14
K_LONG = 0.8
K_SMALL = 0.3
DOJI_PCT = 0.10
MARUBOZU_SHADOW = 0.05
SHADOW_BODY_RATIO = 2.0
MAX_OPPOSITE_SHADOW = 0.1
ENGULF_RATIO = 1.2
PENETRATION = 0.5
TREND_SMA = 20
TREND_LOOKBACK = 5


@dataclass(frozen=True)
class Pattern:
    """One formation: a name, its bias and the bars it spans (oldest first)."""

    name: str
    direction: str
    indexes: tuple[int, ...]

    @property
    def end(self) -> int:
        """Index of the trigger candle — the one the pattern closes on."""
        return self.indexes[-1]


@dataclass(frozen=True)
class _Bar:
    """Pre-computed bar metrics shared by every rule."""

    open: float
    high: float
    low: float
    close: float
    body: float
    range: float
    upper: float
    lower: float
    body_pct: float
    mid: float
    bull: bool
    bear: bool
    atr: float | None
    long: bool
    small: bool
    doji: bool
    marubozu: bool


def atr(candles: Sequence[Candle], period: int = ATR_PERIOD) -> list[float | None]:
    """Wilder's ATR; `None` until the first full window is available.

    Index `i` uses the true range of bar `i` and the average of the previous
    ones, so `atr[i - 1]` is the value a rule may look at on bar `i`.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    count = len(candles)
    out: list[float | None] = [None] * count
    if count < period:
        return out

    true_ranges: list[float] = []
    for index, candle in enumerate(candles):
        if index == 0:
            true_range = candle.high - candle.low
        else:
            previous_close = candles[index - 1].close
            true_range = max(
                candle.high - candle.low,
                abs(candle.high - previous_close),
                abs(candle.low - previous_close),
            )
        true_ranges.append(true_range)

    value = sum(true_ranges[:period]) / period
    out[period - 1] = value
    for index in range(period, count):
        value = (value * (period - 1) + true_ranges[index]) / period
        out[index] = value
    return out


def sma(values: Sequence[float], period: int) -> list[float | None]:
    """Simple moving average; `None` before the first full window."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    out: list[float | None] = [None] * len(values)
    window_sum = 0.0
    for index, value in enumerate(values):
        window_sum += value
        if index >= period:
            window_sum -= values[index - period]
        if index >= period - 1:
            out[index] = window_sum / period
    return out


def _features(candle: Candle, atr_previous: float | None) -> _Bar:
    body = abs(candle.close - candle.open)
    span = candle.high - candle.low
    upper = candle.high - max(candle.open, candle.close)
    lower = min(candle.open, candle.close) - candle.low
    body_pct = body / span if span > 0 else 0.0
    is_long = atr_previous is not None and body >= K_LONG * atr_previous
    is_small = atr_previous is not None and body <= K_SMALL * atr_previous
    return _Bar(
        open=candle.open,
        high=candle.high,
        low=candle.low,
        close=candle.close,
        body=body,
        range=span,
        upper=upper,
        lower=lower,
        body_pct=body_pct,
        mid=(candle.open + candle.close) / 2.0,
        bull=candle.close > candle.open,
        bear=candle.close < candle.open,
        atr=atr_previous,
        long=is_long,
        small=is_small,
        doji=body_pct <= DOJI_PCT,
        marubozu=span > 0 and (upper + lower) <= MARUBOZU_SHADOW * span and is_long,
    )


def _trend(closes: Sequence[float], line: Sequence[float | None], index: int) -> str:
    """Trend on the bar before the pattern: close vs SMA and vs `lookback` bars."""
    if index < TREND_LOOKBACK or index >= len(closes):
        return FLAT
    reference = closes[index]
    average = line[index]
    earlier = closes[index - TREND_LOOKBACK]
    if average is None:
        return FLAT
    if reference < average and reference < earlier:
        return DOWN
    if reference > average and reference > earlier:
        return UP
    return FLAT


def _inside(value: float, first: float, second: float) -> bool:
    low, high = min(first, second), max(first, second)
    return low <= value <= high


def _long_enough(bar: _Bar, k: float) -> bool:
    return bar.atr is not None and bar.body >= k * bar.atr


def find_patterns(
    candles: Sequence[Candle],
    *,
    atr_period: int = ATR_PERIOD,
    trend_sma: int = TREND_SMA,
    trend_lookback: int = TREND_LOOKBACK,
    gap_required: bool = False,
) -> list[Pattern]:
    """Every pattern that closes on the last candle of its own window.

    `gap_required` follows the specification's MOEX note for Morning/Evening
    Star: by default the middle body may touch the first close (`<=`), with the
    flag it must sit strictly below/above it.

    A bar that belongs to several formations is reported by each of them; the
    page highlights the union of bars and lists all names in the tooltip, which
    keeps the "longer pattern wins" note of the specification a display choice.
    """
    if not candles:
        return []
    atr_values = atr(candles, atr_period)
    closes = [candle.close for candle in candles]
    average = sma(closes, trend_sma)
    bars = [
        _features(candle, atr_values[index - 1] if index else None)
        for index, candle in enumerate(candles)
    ]
    found: list[Pattern] = []

    def trend_before(start: int) -> str:
        return _trend(closes, average, start - 1)

    def add(name: str, direction: str, start: int, end: int) -> None:
        found.append(
            Pattern(name=name, direction=direction, indexes=tuple(range(start, end + 1)))
        )

    for index, bar in enumerate(bars):
        if bar.range <= 0:
            continue
        previous_trend = trend_before(index)

        # --- one candle ---------------------------------------------------
        if (
            bar.lower >= SHADOW_BODY_RATIO * bar.body
            and bar.upper <= MAX_OPPOSITE_SHADOW * bar.range
            and bar.body_pct <= 0.35
            and bar.atr is not None
            and bar.range >= 0.8 * bar.atr
        ):
            if previous_trend == DOWN:
                add("hammer", BULL, index, index)
            elif previous_trend == UP:
                add("hanging_man", BEAR, index, index)

        if (
            bar.upper >= SHADOW_BODY_RATIO * bar.body
            and bar.lower <= MAX_OPPOSITE_SHADOW * bar.range
            and bar.body_pct <= 0.35
            and bar.atr is not None
            and bar.range >= 0.8 * bar.atr
        ):
            if previous_trend == DOWN:
                add("inverted_hammer", BULL, index, index)
            elif previous_trend == UP:
                add("shooting_star", BEAR, index, index)

        if bar.doji and bar.lower >= 0.6 * bar.range and bar.upper <= 0.1 * bar.range:
            add("dragonfly_doji", NEUTRAL, index, index)
        if bar.doji and bar.upper >= 0.6 * bar.range and bar.lower <= 0.1 * bar.range:
            add("gravestone_doji", NEUTRAL, index, index)

        if bar.marubozu:
            if bar.bull:
                add("bullish_marubozu", BULL, index, index)
            elif bar.bear:
                add("bearish_marubozu", BEAR, index, index)
            else:
                add("marubozu", NEUTRAL, index, index)

        # --- two candles --------------------------------------------------
        if index >= 1:
            first = bars[index - 1]
            two_trend = trend_before(index - 1)
            if (
                first.bear
                and bar.bull
                and bar.open <= first.close
                and bar.close >= first.open
                and bar.body >= ENGULF_RATIO * first.body
                and bar.long
                and two_trend == DOWN
            ):
                add("bullish_engulfing", BULL, index - 1, index)
            if (
                first.bull
                and bar.bear
                and bar.open >= first.close
                and bar.close <= first.open
                and bar.body >= ENGULF_RATIO * first.body
                and bar.long
                and two_trend == UP
            ):
                add("bearish_engulfing", BEAR, index - 1, index)

            if (
                first.bear
                and first.long
                and bar.bull
                and bar.open < first.close
                and first.mid < bar.close < first.open
                and two_trend == DOWN
            ):
                add("piercing_line", BULL, index - 1, index)
            if (
                first.bull
                and first.long
                and bar.bear
                and bar.open > first.close
                and first.open > bar.close > first.mid
                and two_trend == UP
            ):
                add("dark_cloud_cover", BEAR, index - 1, index)

        # --- three candles ------------------------------------------------
        if index >= 2:
            first, middle = bars[index - 2], bars[index - 1]
            three_trend = trend_before(index - 2)
            middle_clear = (
                middle.high < first.close if gap_required else middle.high <= first.close
            )
            if (
                first.bear
                and first.long
                and middle.small
                and middle_clear
                and bar.bull
                and bar.close > first.mid
                and three_trend == DOWN
            ):
                add("morning_star", BULL, index - 2, index)
                if middle.doji and middle.high < first.low and middle.high < bar.low:
                    add("bullish_abandoned_baby", BULL, index - 2, index)

            middle_clear_bear = (
                middle.low > first.close if gap_required else middle.low >= first.close
            )
            if (
                first.bull
                and first.long
                and middle.small
                and middle_clear_bear
                and bar.bear
                and bar.close < first.mid
                and three_trend == UP
            ):
                add("evening_star", BEAR, index - 2, index)
                if middle.doji and middle.low > first.high and middle.low > bar.high:
                    add("bearish_abandoned_baby", BEAR, index - 2, index)

            soldiers = (
                first.bull
                and middle.bull
                and bar.bull
                and all(item.body_pct >= 0.6 for item in (first, middle, bar))
                and all(_long_enough(item, 0.6) for item in (first, middle, bar))
                and _inside(middle.open, first.open, first.close)
                and _inside(bar.open, middle.open, middle.close)
                and first.close < middle.close < bar.close
                and all(item.upper <= 0.25 * item.body for item in (first, middle, bar))
                and three_trend != UP
            )
            if soldiers:
                add("three_white_soldiers", BULL, index - 2, index)

            crows = (
                first.bear
                and middle.bear
                and bar.bear
                and all(item.body_pct >= 0.6 for item in (first, middle, bar))
                and all(_long_enough(item, 0.6) for item in (first, middle, bar))
                and _inside(middle.open, first.open, first.close)
                and _inside(bar.open, middle.open, middle.close)
                and first.close > middle.close > bar.close
                and all(item.lower <= 0.25 * item.body for item in (first, middle, bar))
                and three_trend != DOWN
            )
            if crows:
                add("three_black_crows", BEAR, index - 2, index)

            if (
                first.bear
                and first.long
                and middle.bull
                and _inside(middle.open, first.open, first.close)
                and _inside(middle.close, first.open, first.close)
                and bar.bull
                and bar.close > first.open
            ):
                add("three_inside_up", BULL, index - 2, index)
            if (
                first.bull
                and first.long
                and middle.bear
                and _inside(middle.open, first.open, first.close)
                and _inside(middle.close, first.open, first.close)
                and bar.bear
                and bar.close < first.open
            ):
                add("three_inside_down", BEAR, index - 2, index)

        # --- four candles -------------------------------------------------
        if index >= 3:
            first, second, third = bars[index - 3], bars[index - 2], bars[index - 1]
            if (
                first.bear
                and second.bear
                and third.bear
                and first.close > second.close > third.close
                and bar.bull
                and bar.open <= third.close
                and bar.close >= first.open
            ):
                add("bullish_three_line_strike", BULL, index - 3, index)
            if (
                first.bull
                and second.bull
                and third.bull
                and first.close < second.close < third.close
                and bar.bear
                and bar.open >= third.close
                and bar.close <= first.open
            ):
                add("bearish_three_line_strike", BEAR, index - 3, index)

        # --- five candles -------------------------------------------------
        if index >= 4:
            first = bars[index - 4]
            inside_bars = bars[index - 3 : index]
            five_trend = trend_before(index - 4)
            inside_range = all(
                first.low <= item.low and item.high <= first.high for item in inside_bars
            )
            if (
                first.bull
                and first.long
                and all(item.small for item in inside_bars)
                and inside_range
                and bar.bull
                and bar.long
                and bar.close > first.high
                and five_trend == UP
            ):
                add("rising_three_methods", BULL, index - 4, index)
            if (
                first.bear
                and first.long
                and all(item.small for item in inside_bars)
                and inside_range
                and bar.bear
                and bar.long
                and bar.close < first.low
                and five_trend == DOWN
            ):
                add("falling_three_methods", BEAR, index - 4, index)

    found.sort(key=lambda item: (item.end, item.name))
    return found


def summarize(patterns: Sequence[Pattern]) -> dict[str, int]:
    """Counts for the page header: formations and the bars they cover."""
    return {
        "patterns": len(patterns),
        "pattern_bars": len({index for item in patterns for index in item.indexes}),
        "bullish": sum(1 for item in patterns if item.direction == BULL),
        "bearish": sum(1 for item in patterns if item.direction == BEAR),
    }


SATURDAY = 5
#: `candle_source` of a bar the exchange did not trade: the dealer session on a
#: holiday or a weekend (ADR-038 п. 7). Only 1h data carries the value (ADR-031).
NON_TRADING_SOURCE = 2


def is_non_trading_bar(candle: Candle) -> bool:
    """A weekend session (MSK weekday) or a bar the exchange did not trade.

    Candles are stored in MSK, so the weekday is the exchange weekday: the
    calendar catches weekends on every timeframe. `candle_source == 2` adds
    holidays, but the API sets that marker on 1h bars only, so on 4h and 1d
    holidays are not detected — there are no bars for them to drop.
    """
    return candle.open_time.weekday() >= SATURDAY or candle.candle_source == NON_TRADING_SOURCE


def split_non_trading(
    patterns: Sequence[Pattern], candles: Sequence[Candle]
) -> tuple[list[Pattern], list[Pattern]]:
    """Formations clear of non-trading bars and those that touch one.

    A formation is dropped when *any* of its bars is non-trading: a shape
    stretched across a holiday or a weekend session is not the shape the
    detector measured on a continuous series.
    """
    kept: list[Pattern] = []
    dropped: list[Pattern] = []
    for item in patterns:
        target = dropped if any(is_non_trading_bar(candles[i]) for i in item.indexes) else kept
        target.append(item)
    return kept, dropped
