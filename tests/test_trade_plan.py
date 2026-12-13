"""Test TP/SL plans for candlestick patterns (ADR-047)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.market_data.models import Candle
from src.visualization.patterns import BEAR, BULL, NEUTRAL, Pattern
from src.visualization.trade_plan import (
    DEFAULT_MULTIPLIERS,
    NO_ENTRY,
    OPEN,
    SL,
    TP,
    TradePlan,
    multiplier_for,
    plan_trades,
    summarize_trades,
)

START = datetime(2026, 11, 16, 10, 0)


def candle(
    index: int,
    open_: float,
    close: float,
    high: float,
    low: float,
    step: timedelta = timedelta(hours=1),
) -> Candle:
    return Candle(
        open_time=START + step * index,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1,
    )


def series(rows: list[tuple[float, float, float, float]]) -> list[Candle]:
    return [
        candle(index, open_, close, high, low)
        for index, (open_, close, high, low) in enumerate(rows)
    ]


def test_multiplier_follows_the_timeframe():
    assert multiplier_for("1h") == 2.0
    assert multiplier_for("4h") == 3.0
    assert multiplier_for("1d") == 4.0
    assert multiplier_for("30m") == 3.0
    assert DEFAULT_MULTIPLIERS["1d"] == 4.0


def test_long_levels_come_from_the_pattern_bars():
    """Stop sits under the lowest low of both bars, not just the trigger."""
    candles = series(
        [
            (100.0, 100.0, 100.5, 99.5),
            (100.0, 101.0, 101.5, 99.0),  # pattern bar, low 99.0
            (101.0, 102.0, 102.5, 100.5),  # trigger, low 100.5
            (102.0, 103.0, 103.5, 101.5),  # entry bar, open 102.0
        ]
    )
    pattern = Pattern(name="piercing_line", direction=BULL, indexes=(1, 2))
    plan = plan_trades(candles, [pattern], timeframe="1h", sl_pad_bps=0.0)[0]

    assert plan.signal_index == 2
    assert plan.entry_index == 3
    assert plan.entry_price == 102.0
    assert plan.stop == 99.0
    assert plan.take == pytest.approx(102.0 + 2.0 * (102.0 - 99.0))


def test_stop_pad_moves_the_level_outward():
    candles = series(
        [
            (100.0, 101.0, 101.5, 99.0),
            (101.0, 102.0, 102.5, 100.0),
            (102.0, 102.0, 102.0, 102.0),
        ]
    )
    pattern = Pattern(name="hammer", direction=BULL, indexes=(0,))
    plan = plan_trades(candles, [pattern], sl_pad_bps=100.0)[0]
    assert plan.stop == pytest.approx(99.0 * (1 - 0.01))
    assert plan.stop < 99.0


def test_short_levels_are_mirrored():
    candles = series(
        [
            (100.0, 99.0, 100.5, 98.5),
            (99.0, 98.0, 101.0, 97.5),  # pattern bar, high 101.0
            (98.0, 97.0, 98.5, 96.5),  # trigger, high 98.5
            (97.0, 96.0, 97.5, 95.5),  # entry bar, open 97.0
        ]
    )
    pattern = Pattern(name="shooting_star", direction=BEAR, indexes=(1, 2))
    plan = plan_trades(candles, [pattern], timeframe="1d", sl_pad_bps=0.0)[0]

    assert plan.entry_price == 97.0
    assert plan.stop == 101.0
    assert plan.take == pytest.approx(97.0 - 4.0 * (101.0 - 97.0))


def test_take_profit_is_hit_and_result_is_positive():
    candles = series(
        [
            (100.0, 100.0, 100.5, 99.0),
            (100.0, 100.0, 100.5, 99.5),
            (100.0, 101.0, 101.0, 100.0),  # entry bar, open 100, TP 102
            (101.0, 102.0, 103.0, 100.5),  # TP reached here
        ]
    )
    pattern = Pattern(name="hammer", direction=BULL, indexes=(0, 1))
    plan = plan_trades(candles, [pattern], timeframe="1h", sl_pad_bps=0.0)[0]

    assert plan.exit_kind == TP
    assert plan.exit_index == 3
    assert plan.exit_price == pytest.approx(102.0)
    assert plan.result_pct == pytest.approx(2.0)
    assert plan.result_r == pytest.approx(2.0)
    assert plan.won is True


def test_stop_wins_when_both_levels_are_touched_in_one_bar():
    candles = series(
        [
            (100.0, 100.0, 100.5, 99.0),
            (100.0, 100.0, 100.5, 99.5),
            (100.0, 100.0, 100.4, 99.9),  # entry bar, open 100
            (100.0, 100.0, 104.0, 97.0),  # hits TP 102 and SL 98
        ]
    )
    pattern = Pattern(name="hammer", direction=BULL, indexes=(0, 1))
    plan = plan_trades(candles, [pattern], timeframe="1h", sl_pad_bps=0.0)[0]

    assert plan.exit_kind == SL
    assert plan.exit_price == pytest.approx(99.0)
    assert plan.result_pct == pytest.approx(-1.0)
    assert plan.won is False


def test_walk_stops_at_the_bar_limit_and_marks_the_trade_open():
    rows = [(100.0, 100.0, 100.4, 99.9)] * 40
    rows[0] = (100.0, 100.0, 100.4, 98.0)  # stop level far below the noise
    rows[1] = (100.0, 100.0, 100.4, 99.0)
    candles = series(rows)
    pattern = Pattern(name="hammer", direction=BULL, indexes=(0, 1))
    plan = plan_trades(candles, [pattern], timeframe="1h", sl_pad_bps=0.0, max_bars=5)[0]

    assert plan.exit_kind == OPEN
    assert plan.entry_index == 2
    assert plan.exit_index == 7
    assert plan.closed is False


def test_neutral_patterns_get_no_trade():
    candles = series([(100.0, 100.0, 101.0, 99.0), (100.0, 100.0, 101.0, 99.0)])
    pattern = Pattern(name="dragonfly_doji", direction=NEUTRAL, indexes=(0,))
    assert plan_trades(candles, [pattern]) == []


def test_pattern_on_the_last_bar_has_no_entry():
    candles = series([(100.0, 100.0, 101.0, 99.0), (100.0, 100.0, 101.0, 99.0)])
    pattern = Pattern(name="hammer", direction=BULL, indexes=(1,))
    plan = plan_trades(candles, [pattern])[0]
    assert plan.exit_kind == NO_ENTRY
    assert plan.entry_index is None
    assert plan.closed is False


def test_zero_risk_plan_is_skipped():
    candles = series(
        [
            (100.0, 100.0, 100.0, 100.0),
            (100.0, 100.0, 100.0, 100.0),
        ]
    )
    pattern = Pattern(name="hammer", direction=BULL, indexes=(0,))
    assert plan_trades(candles, [pattern], sl_pad_bps=0.0) == []


def test_days_count_from_the_entry_bar_to_the_exit_bar():
    candles = [
        candle(0, 100.0, 100.0, 100.5, 99.0),
        candle(1, 100.0, 100.0, 100.5, 99.5),
        candle(2, 100.0, 100.0, 100.4, 99.9, step=timedelta(days=1)),
        candle(3, 100.0, 104.0, 105.0, 100.0, step=timedelta(days=1)),
    ]
    pattern = Pattern(name="hammer", direction=BULL, indexes=(0, 1))
    plan = plan_trades(candles, [pattern], timeframe="1d", sl_pad_bps=0.0)[0]
    assert plan.exit_kind == TP
    assert plan.days == 1.0
    assert plan.bars_held == 1


def test_summary_counts_closed_trades_and_the_win_rate():
    plans = [
        TradePlan("a", BULL, 0, 1, 100.0, 98.0, 104.0, 2, 104.0, TP, 1, 0.1, 4.0, 2.0),
        TradePlan("b", BULL, 0, 1, 100.0, 98.0, 104.0, 2, 98.0, SL, 1, 0.1, -2.0, -1.0),
        TradePlan("c", BULL, 0, 1, 100.0, 98.0, 104.0, 5, 101.0, OPEN, 4, 0.4, None, None),
        TradePlan("d", BEAR, 5, None, None, 98.0, None, None, None, NO_ENTRY, None, None, None, None),
    ]
    summary = summarize_trades(plans)
    assert summary["trades"] == 4
    assert summary["closed"] == 2
    assert summary["wins"] == 1
    assert summary["win_rate"] == 50.0
    assert summary["avg_pct"] == 1.0


def test_summary_of_an_empty_list():
    assert summarize_trades([]) == {
        "trades": 0,
        "closed": 0,
        "wins": 0,
        "win_rate": 0.0,
        "avg_pct": 0.0,
    }


def test_max_bars_must_be_positive():
    with pytest.raises(ValueError):
        plan_trades([], [], max_bars=0)
