"""H2a rules and the counting report: conditions, exits, exclusions (ADR-038)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from scripts.h2a_power import build_payload
from src.backtest.anomaly_reversal import (
    AnomalyRules,
    AnomalyTrade,
    count_trades,
    rolling_atr,
    sigma_bps,
)
from src.market_data.models import Candle

RULES = AnomalyRules()
DAY = datetime(2024, 3, 4, 10, 0, tzinfo=UTC)  # Monday 13:00 MSK


def hour(index: int, *, start: datetime = DAY) -> datetime:
    return start + timedelta(hours=index)


def flat(count: int, *, start: datetime = DAY, price: float = 100.0) -> list[Candle]:
    """Quiet bars: range 0.1, volume 1000 — they never trigger a signal."""
    return [
        Candle(
            open_time=hour(index, start=start),
            open=price,
            high=price + 0.05,
            low=price - 0.05,
            close=price,
            volume=1000,
        )
        for index in range(count)
    ]


def shock(candles: list[Candle], index: int, *, drop: float = 3.0, volume: int = 10_000) -> None:
    """Turn one bar into a wide down bar on a volume spike."""
    candle = candles[index]
    price = candle.open
    candles[index] = Candle(
        open_time=candle.open_time,
        open=price,
        high=price + 0.02,
        low=price - drop,
        close=price - drop,
        volume=volume,
        candle_source=candle.candle_source,
    )


def test_atr_uses_only_previous_bars() -> None:
    candles = flat(30)
    shock(candles, 25, drop=50.0)

    atr = rolling_atr(candles, 20)
    before_shock, after_shock = atr[25], atr[26]

    # ATR at 25 is built from bars 5..24: the shock at 25 cannot be inside it.
    assert before_shock is not None and after_shock is not None
    assert before_shock == atr[24]
    assert after_shock > before_shock


def test_a_wide_down_bar_on_volume_produces_one_trade() -> None:
    candles = flat(40)
    shock(candles, 25)

    trades = count_trades("TEST", candles, RULES)

    assert len(trades) == 1
    trade = trades[0]
    assert trade.signal_index == 25
    assert trade.entry_index == 26
    assert trade.exit_index == 28
    assert trade.exit_reason == "time"
    assert trade.entry_price == candles[26].open
    assert trade.exit_price == candles[28].close
    # A time exit fills at the close, so it is timestamped at the bar end.
    assert trade.exit_time == candles[28].open_time + timedelta(hours=1)


def test_an_up_bar_is_not_a_signal() -> None:
    candles = flat(40)
    shock(candles, 25)
    candle = candles[25]
    candles[25] = Candle(
        open_time=candle.open_time,
        open=candle.open,
        high=candle.open + 3.0,
        low=candle.open,
        close=candle.open + 3.0,
        volume=candle.volume,
    )

    assert count_trades("TEST", candles, RULES) == []


def test_a_narrow_bar_is_not_a_signal() -> None:
    candles = flat(40)
    # ATR of the quiet bars is 0.1, so the bar must stay under 2.5 * 0.1.
    shock(candles, 25, drop=0.1, volume=10_000)

    assert count_trades("TEST", candles, RULES) == []


def test_a_quiet_volume_is_not_a_signal() -> None:
    candles = flat(40)
    shock(candles, 25, volume=1000)

    assert count_trades("TEST", candles, RULES) == []


def test_the_stop_exits_at_the_next_open() -> None:
    candles = flat(40)
    shock(candles, 25)
    entry = candles[26]
    # Bar 27 closes far below entry - 2 * ATR.
    candles[27] = Candle(
        open_time=entry.open_time + timedelta(hours=1),
        open=entry.open,
        high=entry.open,
        low=entry.open - 20.0,
        close=entry.open - 20.0,
        volume=1000,
    )
    next_open_price = entry.open - 5.0
    candles[28] = Candle(
        open_time=entry.open_time + timedelta(hours=2),
        open=next_open_price,
        high=next_open_price,
        low=next_open_price,
        close=next_open_price,
        volume=1000,
    )

    trades = count_trades("TEST", candles, RULES)

    assert len(trades) == 1
    trade = trades[0]
    assert trade.exit_reason == "stop"
    assert trade.exit_index == 28
    # A close-based stop is filled at the next open, not at the stop level.
    assert trade.exit_price == next_open_price
    assert trade.exit_time == candles[28].open_time


def test_the_stop_on_the_last_held_bar_exits_at_that_close() -> None:
    candles = flat(40)
    shock(candles, 25)
    entry = candles[26]
    candles[28] = Candle(
        open_time=entry.open_time + timedelta(hours=2),
        open=entry.open,
        high=entry.open,
        low=entry.open - 20.0,
        close=entry.open - 20.0,
        volume=1000,
    )

    trades = count_trades("TEST", candles, RULES)

    assert trades[0].exit_reason == "stop_last_bar"
    assert trades[0].exit_index == 28
    # The last-bar stop cannot wait for the next open: it fills at this close.
    assert trades[0].exit_price == candles[28].close
    assert trades[0].exit_time == candles[28].open_time + timedelta(hours=1)


def test_a_weekend_source_bar_anywhere_in_the_window_blocks_the_trade() -> None:
    candles = flat(40)
    shock(candles, 25)
    entry = candles[27]
    candles[27] = Candle(
        open_time=entry.open_time,
        open=entry.open,
        high=entry.high,
        low=entry.low,
        close=entry.close,
        volume=entry.volume,
        candle_source=2,
    )

    assert count_trades("TEST", candles, RULES) == []


def test_the_first_bar_of_a_session_is_never_the_signal() -> None:
    # Five bars a day at 11:00-15:00 MSK. Bar 20 is 11:00 of the fifth date: it
    # passes the hour rule and is still the first bar of that session.
    candles: list[Candle] = []
    for day in range(6):
        for offset in range(5):
            moment = datetime(2024, 3, 4, 8, 0, tzinfo=UTC) + timedelta(
                days=day, hours=offset
            )
            candles.append(
                Candle(
                    open_time=moment,
                    open=100.0,
                    high=100.05,
                    low=99.95,
                    close=100.0,
                    volume=1000,
                )
            )
    shock(candles, 20)

    assert count_trades("TEST", candles, RULES) == []


def test_the_signal_hour_must_be_inside_the_main_session() -> None:
    # 16:00 MSK is outside 11:00-15:00.
    start = datetime(2024, 3, 4, 13, 0, tzinfo=UTC)  # 16:00 MSK
    candles = flat(40, start=start)
    shock(candles, 25)

    assert count_trades("TEST", candles, RULES) == []


def test_the_2022_halt_window_is_excluded() -> None:
    start = datetime(2022, 3, 10, 8, 0, tzinfo=UTC)  # 11:00 MSK, inside the halt
    candles = flat(40, start=start)
    shock(candles, 25)

    assert count_trades("TEST", candles, RULES) == []


def test_the_ex_dividend_date_is_excluded() -> None:
    candles = flat(40)
    shock(candles, 25)
    ex_dates = frozenset({candles[25].open_time.date()})

    assert count_trades("TEST", candles, RULES, ex_dates=ex_dates) == []


def test_an_open_position_ignores_a_new_signal() -> None:
    candles = flat(60)
    shock(candles, 25)
    shock(candles, 27)  # inside the three-bar hold of the first trade

    trades = count_trades("TEST", candles, RULES)

    assert len(trades) == 1


def test_the_bar_that_closes_on_a_stop_does_not_open_a_new_trade() -> None:
    # The stop is decided by the close of bar 26 (t+1) and filled at the open of
    # bar 27. A signal on bar 26 would enter at that same open, but the rule
    # waits one bar: no position is opened on the bar that closes the previous
    # one (ADR-038, correction). Otherwise the two trades would sit back to back
    # on one ticker and inflate the clustering the MDE already understates.
    candles = flat(60)
    shock(candles, 25)
    entry = candles[26]
    candles[26] = Candle(
        open_time=entry.open_time,
        open=entry.open,
        high=entry.open,
        low=entry.open - 20.0,
        close=entry.open - 20.0,
        volume=10_000,
    )

    trades = count_trades("TEST", candles, RULES)

    assert len(trades) == 1
    assert trades[0].signal_index == 25
    assert trades[0].exit_reason == "stop"
    assert trades[0].exit_index == 27


def test_the_bar_that_closes_on_time_does_not_open_a_new_trade() -> None:
    # The first trade exits at the close of bar 28. Bar 28 is also a valid signal
    # bar (wide, down, on volume) and would enter at the open of bar 29, but it
    # is the bar that closes the previous trade: the entry is skipped.
    candles = flat(60)
    shock(candles, 25)
    # Bar 28 must stay above the stop: entry - 2 * ATR20_t = 100 - 0.2 = 99.8.
    # Range 0.8 >= 2.5 * ATR20_28 (~0.62, the shock at 25 is inside that window),
    # close 99.9 is below the open but above the stop.
    candles[28] = Candle(
        open_time=candles[28].open_time,
        open=100.0,
        high=100.0,
        low=99.2,
        close=99.9,
        volume=10_000,
    )

    trades = count_trades("TEST", candles, RULES)

    assert len(trades) == 1
    assert trades[0].signal_index == 25
    assert trades[0].exit_reason == "time"
    assert trades[0].exit_index == 28


def test_sigma_needs_two_trades() -> None:
    assert sigma_bps([]) is None
    trade = AnomalyTrade(
        ticker="TEST",
        signal_index=0,
        entry_index=1,
        exit_index=2,
        entry_time=DAY,
        exit_time=DAY,
        entry_price=100.0,
        exit_price=101.0,
        exit_reason="time",
    )
    assert sigma_bps([trade]) is None


def trade_at(entry_price: float, exit_price: float) -> AnomalyTrade:
    return AnomalyTrade(
        ticker="TEST",
        signal_index=0,
        entry_index=1,
        exit_index=2,
        entry_time=DAY,
        exit_time=DAY,
        entry_price=entry_price,
        exit_price=exit_price,
        exit_reason="time",
    )


def key_tokens(node: object) -> set[str]:
    """Word tokens of every mapping key at any depth.

    Tokens, not substrings: `signal_hours` must not read as `sign`.
    """
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            found |= {token for token in re.split(r"[^a-z0-9]+", str(key).lower()) if token}
            found |= key_tokens(value)
    elif isinstance(node, list):
        for item in node:
            found |= key_tokens(item)
    return found


def test_the_report_has_no_mean_fields_at_any_depth() -> None:
    rules = RULES
    trade = trade_at(100.0, 101.0)
    payload = build_payload(
        rules=rules,
        train=[trade],
        sealed=[],
        results=[(rules, [trade], [])],
        threshold=1000,
        target_bps=25.0,
        sealed_start=datetime(2026, 10, 1, tzinfo=UTC).date(),
    )

    forbidden = {"mean", "median", "avg", "average", "win", "hit", "sign", "pnl", "profit"}
    # `rules` describes the thresholds (a volume multiple), never an outcome.
    assert not (key_tokens(payload) & forbidden)
    assert payload["sigma_bps"] is None  # one trade: no dispersion to report
    assert payload["train_trades"] == 1


def test_sigma_is_dispersion_not_a_mean() -> None:
    # Symmetric outcomes: the mean is zero, the dispersion is not. A report that
    # returned the mean would print 0 here and hide the width (ADR-038).
    trades = [trade_at(100.0, 101.0), trade_at(100.0, 99.0)]

    sigma = sigma_bps(trades)

    assert sigma is not None
    assert abs(sigma - 141.42135623730951) < 1e-6
    assert sigma > 0
