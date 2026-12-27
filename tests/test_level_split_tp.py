"""Split takes: one position in equal parts, stop moved after a take (ADR-058)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

import pytest

from config.commissions import TRANSACTION_COMMISSION_PERCENT
from src.backtest.causality import execution_violations
from src.backtest.exit_policy import ByRuleExitPolicy
from src.backtest.exit_rules import LevelSplitTakeRule, build_exit_rule
from src.backtest.simulator import SizingRules, TradeSimulator
from src.market_data.models import Candle
from src.strategies.base_strategy import PartialExit, Signal, Trade
from src.strategies.level_breakout import LevelBreakoutStrategy

START = datetime(2026, 1, 1, 10, 0)
LADDER = [0.5, 1.0, 1.5]
LOCK = 0.3


def make_candles(ohlc: list[tuple[float, float, float, float]]) -> list[Candle]:
    return [
        Candle(
            open_time=START + timedelta(hours=index),
            open=open_,
            high=high,
            low=low,
            close=close,
            volume=100,
            is_complete=True,
        )
        for index, (open_, high, low, close) in enumerate(ohlc)
    ]


def signal(index: int = 0, **metadata: object) -> Signal:
    payload: dict[str, object] = {
        "stop_price": 99.0,
        "tp_percent": LADDER[-1],
        "tp_percents": list(LADDER),
        "stop_lock_pct": LOCK,
    }
    payload.update(metadata)
    return Signal(
        timestamp=START + timedelta(hours=index),
        candle_index=index,
        signal_type="BULLISH",
        price=100.0,
        metadata=payload,
    )


def run(
    candles: list[Candle],
    signals: list[Signal],
    rule: LevelSplitTakeRule | None = None,
    **config: object,
) -> list[Trade]:
    """Simulate with the real PnL path of the strategy, so parts are summed."""
    rule = rule or LevelSplitTakeRule()
    strategy = LevelBreakoutStrategy("4h", dict(config) or None)
    simulator = TradeSimulator(
        exit_policy=ByRuleExitPolicy(rule),
        sizing=SizingRules(initial_balance=100_000.0, position_size_percent=100.0),
        on_close=strategy._calculate_pnl,
        exit_rule=rule,
    )
    return simulator.run(candles, signals)


def entry_bars() -> list[tuple[float, float, float, float]]:
    """Signal bar and the entry bar: entry at 100.0, stop at 99.0."""
    return [(100.0, 100.5, 99.5, 100.0), (100.0, 100.5, 99.5, 100.0)]


def test_build_exit_rule_accepts_the_split_rule() -> None:
    rule = build_exit_rule({"rule": "level_split_tp"}, where="level_breakout/4h")

    assert isinstance(rule, LevelSplitTakeRule)
    assert rule.wait_bars_after_exit == 0


def test_the_ladder_is_built_from_the_percentages_of_the_entry() -> None:
    rule = LevelSplitTakeRule()

    plan = rule.entry_plan(100.0, 100.0, True, signal())

    assert plan.tp_levels == pytest.approx((100.5, 101.0, 101.5))
    assert plan.stop_after == pytest.approx((100.0, 100.3))


def test_a_counter_level_caps_every_take_above_it() -> None:
    rule = LevelSplitTakeRule()
    sig = signal(tp_cap=100.8)

    plan = rule.entry_plan(100.0, 100.0, True, sig)
    take, _ = rule.entry_levels(100.0, True, sig)

    assert plan.tp_levels == pytest.approx((100.5, 100.8, 100.8))
    assert take == pytest.approx(100.8)


def test_the_rule_requires_the_ladder() -> None:
    rule = LevelSplitTakeRule()
    sig = signal()
    del sig.metadata["tp_percents"]

    with pytest.raises(ValueError, match="tp_percents"):
        rule.entry_levels(100.0, True, sig)


def test_the_first_take_closes_a_third_and_moves_the_stop_to_the_entry() -> None:
    candles = make_candles([*entry_bars(), (100.0, 100.6, 99.9, 100.4)])

    trades = run(candles, [signal()])

    trade = trades[0]
    assert trade.is_open(), "two parts are still on"
    assert len(trade.partials) == 1
    assert trade.partials[0].fraction == pytest.approx(1 / 3)
    assert trade.partials[0].raw_price == pytest.approx(100.5)
    assert trade.sl_level == pytest.approx(100.0), "breakeven after the first take"


def test_the_second_take_locks_the_stop_above_the_entry() -> None:
    candles = make_candles([*entry_bars(), (100.0, 101.1, 99.9, 100.9)])

    trades = run(candles, [signal()])

    trade = trades[0]
    assert [part.raw_price for part in trade.partials] == pytest.approx([100.5, 101.0])
    assert trade.sl_level == pytest.approx(100.3), "entry plus the lock percent"


def test_the_remainder_is_closed_by_the_moved_stop() -> None:
    candles = make_candles(
        [
            *entry_bars(),
            (100.0, 101.1, 99.9, 100.9),  # two takes
            (100.9, 101.0, 100.1, 100.2),  # back to the locked stop
        ]
    )

    trades = run(candles, [signal()])

    trade = trades[0]
    assert not trade.is_open()
    assert len(trade.partials) == 3
    assert trade.partials[-1].exit_type == "SL"
    assert trade.partials[-1].raw_price == pytest.approx(100.3)
    assert trade.partials[-1].fraction == pytest.approx(1 / 3)
    assert trade.pnl_percent is not None and trade.pnl_percent > 0, (
        "two takes and a locked stop make a winner"
    )


def test_a_bar_that_touches_the_stop_and_a_take_books_only_the_stop() -> None:
    candles = make_candles([*entry_bars(), (100.0, 101.6, 98.0, 99.0)])

    trades = run(candles, [signal()])

    trade = trades[0]
    assert not trade.is_open()
    assert trade.partials == [], "the whole position closes in one fill"
    assert trade.exit_type == "SL"
    assert trade.raw_exit_price == pytest.approx(99.0)
    assert trade.pnl_percent is not None and trade.pnl_percent < 0


def test_a_moved_stop_starts_working_on_the_next_bar() -> None:
    candles = make_candles(
        [
            *entry_bars(),
            (100.0, 100.6, 99.6, 100.4),  # the first take, then a dip below entry
        ]
    )

    trades = run(candles, [signal()])

    trade = trades[0]
    assert trade.is_open(), "the stop moved by this bar cannot fire inside it"
    assert trade.sl_level == pytest.approx(100.0)


def test_one_bar_can_take_two_parts_and_move_the_stop_twice() -> None:
    candles = make_candles([*entry_bars(), (100.0, 101.2, 99.9, 101.1)])

    trades = run(candles, [signal()])

    trade = trades[0]
    assert [part.raw_price for part in trade.partials] == pytest.approx([100.5, 101.0])
    assert trade.sl_level == pytest.approx(100.3)


def test_the_open_fee_is_charged_once_for_the_whole_position() -> None:
    candles = make_candles(
        [
            *entry_bars(),
            (100.0, 101.1, 99.9, 100.9),
            (100.9, 101.0, 100.1, 100.2),
        ]
    )

    trade = run(candles, [signal()], commission_mode="ALL")[0]

    rate = TRANSACTION_COMMISSION_PERCENT / 100.0
    assert trade.commission_open == pytest.approx(trade.quantity * rate)
    assert trade.commission_close > 0.0
    assert trade.commission_total == pytest.approx(
        trade.commission_open + trade.commission_close + trade.commission_margin
    )


def split_series() -> list[tuple[float, float, float, float]]:
    """Signal, entry, then the first take, the second take and the moved stop."""
    return [
        *entry_bars(),
        (100.0, 100.6, 99.6, 100.4),
        (100.4, 101.1, 100.2, 101.0),
        (101.0, 101.0, 100.2, 100.3),
    ]


def test_the_parts_do_not_depend_on_the_future() -> None:
    """Cutting the future off must not change the parts already booked."""
    candles = make_candles(split_series())

    full = run(candles, [signal()])[0]
    cut_index = len(candles) - 1
    partial = run(candles[:cut_index], [signal()])[0]

    def shape(parts: Sequence[PartialExit]) -> list[tuple[int, float, float, str]]:
        return [
            (part.index, round(part.raw_price, 6), round(part.fraction, 6), part.exit_type)
            for part in parts
            if part.index < cut_index
        ]

    assert shape(full.partials) == shape(partial.partials)
    assert len(shape(full.partials)) == 2
    assert partial.is_open(), "the stop that closes the remainder is still ahead"


def test_the_split_trades_pass_the_execution_audit() -> None:
    candles = make_candles(split_series())

    trades = run(candles, [signal()])

    assert execution_violations(trades, [signal()], candles) == []
