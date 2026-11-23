"""H2a: reversal after an abnormal hourly bar. Counting only (ADR-038).

The module answers one question before any strategy exists: how many trades the
frozen rules produce, and how dispersed their three-bar outcome is. It never
reports a mean, a sign or a hit rate: those are results, and the idea must be
judged by `evaluate`/`verdict`, not by a pre-check (ADR-033 п. 9).

Rules, fixed before the count:

- signal bar `t` (closed): `close < open`, `high - low >= k * ATR20`,
  `volume >= m * median(volume, 20)`; both indicators use bars before `t` only;
- signal hours are the main session (11:00-15:00 MSK): the opening hour is
  excluded because the auction widens it, and the morning and evening sessions
  are thinner;
- entry at the open of `t+1`, exit at the close of `t+3`;
- stop by close: `close <= entry - 2.0 * ATR20_t`, filled at the next open;
  on `t+3` the stop and the time exit coincide, so the stop only matters on
  `t+1` and `t+2`;
- one position per ticker, a new signal while a position is open is ignored;
- no overnight: `t..t+3` must be the same session (same MSK date, main hours);
- excluded: `candle_source = 2` on any of `t..t+3`, zero-volume bars, the first
  bar of a session as the signal bar, the ex-dividend date, 2022-02-24..2022-03-31.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from src.market_data.models import Candle

MSK = ZoneInfo("Europe/Moscow")

# One 1h bar: an exit at the close of a bar is timestamped at the end of it,
# because OHLC does not say when inside the bar the stop was hit.
BAR_DURATION = timedelta(hours=1)

MAIN_SESSION_HOURS: tuple[int, ...] = (10, 11, 12, 13, 14, 15, 16, 17, 18)
SIGNAL_HOURS: tuple[int, ...] = (11, 12, 13, 14, 15)
BLOCKED_START = date(2022, 2, 24)
BLOCKED_END = date(2022, 3, 31)


@dataclass(frozen=True)
class AnomalyRules:
    """One registered parameter set: no grid is allowed by ADR-038."""

    atr_period: int = 20
    atr_multiple: float = 2.5
    volume_multiple: float = 1.5
    volume_period: int = 20
    hold_bars: int = 3
    sl_atr_multiple: float = 2.0
    signal_hours: tuple[int, ...] = SIGNAL_HOURS
    session_hours: tuple[int, ...] = MAIN_SESSION_HOURS
    blocked_start: date = BLOCKED_START
    blocked_end: date = BLOCKED_END

    @property
    def min_bars(self) -> int:
        return max(self.atr_period, self.volume_period) + 1

    def describe(self) -> dict:
        return {
            "atr_period": self.atr_period,
            "atr_multiple": self.atr_multiple,
            "volume_multiple": self.volume_multiple,
            "volume_period": self.volume_period,
            "hold_bars": self.hold_bars,
            "sl_atr_multiple": self.sl_atr_multiple,
            "signal_hours": list(self.signal_hours),
            "session_hours": list(self.session_hours),
            "blocked": [self.blocked_start.isoformat(), self.blocked_end.isoformat()],
        }


@dataclass(frozen=True)
class AnomalyTrade:
    """What the count needs from a trade: when, and how wide the outcome is."""

    ticker: str
    signal_index: int
    entry_index: int
    exit_index: int
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    exit_reason: str

    @property
    def return_bps(self) -> float:
        return (self.exit_price / self.entry_price - 1.0) * 10_000.0


def _msk(moment: datetime) -> datetime:
    return moment.astimezone(MSK) if moment.tzinfo else moment


def true_ranges(candles: list[Candle]) -> list[float]:
    ranges: list[float] = []
    for index, candle in enumerate(candles):
        if index == 0:
            ranges.append(candle.high - candle.low)
            continue
        previous_close = candles[index - 1].close
        ranges.append(
            max(
                candle.high - candle.low,
                abs(candle.high - previous_close),
                abs(candle.low - previous_close),
            )
        )
    return ranges


def rolling_atr(candles: list[Candle], period: int) -> list[float | None]:
    """ATR of the bars *before* each index: `atr[i]` never uses bar `i`."""
    ranges = true_ranges(candles)
    result: list[float | None] = [None] * len(candles)
    for index in range(period, len(candles)):
        result[index] = sum(ranges[index - period : index]) / period
    return result


def rolling_median_volume(candles: list[Candle], period: int) -> list[float | None]:
    """Median volume of the bars *before* each index."""
    result: list[float | None] = [None] * len(candles)
    for index in range(period, len(candles)):
        window = [candle.volume for candle in candles[index - period : index]]
        result[index] = float(statistics.median(window))
    return result


def first_bar_indices(candles: list[Candle]) -> set[int]:
    """Indices of bars that open their MSK date."""
    seen: set[date] = set()
    firsts: set[int] = set()
    for index, candle in enumerate(candles):
        day = _msk(candle.open_time).date()
        if day not in seen:
            seen.add(day)
            firsts.add(index)
    return firsts


def in_blocked_window(moment: datetime, rules: AnomalyRules) -> bool:
    day = _msk(moment).date()
    return rules.blocked_start <= day <= rules.blocked_end


def count_trades(
    ticker: str,
    candles: list[Candle],
    rules: AnomalyRules,
    *,
    ex_dates: frozenset[date] = frozenset(),
) -> list[AnomalyTrade]:
    """Every trade the frozen rules produce on one prepared series."""
    if len(candles) < rules.min_bars + rules.hold_bars:
        return []

    atr = rolling_atr(candles, rules.atr_period)
    median_volume = rolling_median_volume(candles, rules.volume_period)
    firsts = first_bar_indices(candles)
    trades: list[AnomalyTrade] = []
    next_free = 0

    for index in range(len(candles)):
        if index < next_free or index in firsts:
            continue
        atr_now = atr[index]
        volume_now = median_volume[index]
        if not atr_now or not volume_now:
            continue

        signal = candles[index]
        moment = _msk(signal.open_time)
        if moment.hour not in rules.signal_hours:
            continue
        if in_blocked_window(moment, rules) or moment.date() in ex_dates:
            continue
        if signal.close >= signal.open:
            continue
        if signal.high - signal.low < rules.atr_multiple * atr_now:
            continue
        if signal.volume < rules.volume_multiple * volume_now:
            continue

        window = [candles[index + offset] for offset in range(rules.hold_bars + 1)]
        if any(candle.candle_source == 2 for candle in window):
            continue
        if any(_msk(candle.open_time).hour not in rules.session_hours for candle in window):
            continue
        if len({_msk(candle.open_time).date() for candle in window}) != 1:
            continue

        entry_index = index + 1
        entry_price = candles[entry_index].open
        stop_level = entry_price - rules.sl_atr_multiple * atr_now

        exit_index = index + rules.hold_bars
        exit_reason = "time"
        for offset in range(1, rules.hold_bars + 1):
            bar_index = index + offset
            if candles[bar_index].close > stop_level:
                continue
            if offset < rules.hold_bars:
                exit_index = bar_index + 1
                exit_reason = "stop"
            else:
                # The stop fires on the last held bar: exiting at the next open
                # would be an overnight hold, which the rules forbid.
                exit_index = bar_index
                exit_reason = "stop_last_bar"
            break

        if exit_reason == "stop":
            # The stop is decided by the close but filled at the next open.
            exit_time = candles[exit_index].open_time
            exit_price = candles[exit_index].open
        else:
            # Time exit, and the stop on the last held bar, both fill at the close.
            exit_time = candles[exit_index].open_time + BAR_DURATION
            exit_price = candles[exit_index].close

        trades.append(
            AnomalyTrade(
                ticker=ticker,
                signal_index=index,
                entry_index=entry_index,
                exit_index=exit_index,
                entry_time=candles[entry_index].open_time,
                exit_time=exit_time,
                entry_price=entry_price,
                exit_price=exit_price,
                exit_reason=exit_reason,
            )
        )
        next_free = exit_index + 1

    return trades


def sigma_bps(trades: list[AnomalyTrade]) -> float | None:
    """Dispersion of the three-bar outcome. Never a mean: ADR-038."""
    if len(trades) < 2:
        return None
    return statistics.stdev(trade.return_bps for trade in trades)
