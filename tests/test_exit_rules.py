"""Bar-level exit rules: time exit, close-based stop, and the untouched default."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.backtest.costs import BpsCosts
from src.backtest.exit_policy import (
    ByRuleExitPolicy,
    ExitPolicyConfig,
    ExitPolicyConflictError,
    MissingExitPolicyError,
    PercentExitPolicy,
    clear_exit_policy_cache,
    load_exit_policies,
    resolve_exit_policy,
)
from src.backtest.exit_rules import TimeStopExitRule, build_exit_rule
from src.backtest.simulator import SizingRules, TradeSimulator
from src.market_data.models import Candle
from src.strategies.base_strategy import Signal

START = datetime(2026, 1, 1, 12, 0, 0)


def make_candles(ohlc: list[tuple[float, float, float, float]]) -> list[Candle]:
    """Candles from (open, high, low, close), one hour apart."""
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


def simple_pnl(trade, balance: float) -> None:
    shares = trade.quantity / trade.entry_price
    if trade.is_long():
        pnl = shares * (trade.exit_price - trade.entry_price)
    else:
        pnl = shares * (trade.entry_price - trade.exit_price)
    trade.pnl_abs = pnl
    trade.pnl_percent = pnl / trade.quantity * 100.0


def signal(index: int, *, offset: float | None = 10.0, signal_type: str = "BULLISH") -> Signal:
    metadata = {} if offset is None else {"stop_offset": offset}
    return Signal(
        timestamp=START + timedelta(hours=index),
        candle_index=index,
        signal_type=signal_type,
        price=100.0,
        metadata=metadata,
    )


def run(
    candles: list[Candle],
    signals: list[Signal],
    *,
    exit_rule=None,
    policy=None,
    tp: float = 50.0,
    sl: float = 50.0,
    costs=None,
    bar_duration: timedelta | None = None,
):
    simulator = TradeSimulator(
        exit_policy=policy or PercentExitPolicy(tp_percent=tp, sl_percent=sl),
        sizing=SizingRules(initial_balance=1000.0, position_size_percent=100.0),
        on_close=simple_pnl,
        exit_rule=exit_rule,
        costs=costs,
        bar_duration=bar_duration,
    )
    return simulator.run(candles, signals)


def flat_path(bars: int = 10) -> list[Candle]:
    """Quiet bars around 100: no level is touched, the rule alone decides."""
    return make_candles([(100.0, 100.5, 99.5, 100.0)] * bars)


# ── TimeStopExitRule ────────────────────────────────────────────────────────


def test_entry_levels_take_the_stop_from_the_signal_and_drop_the_take_profit() -> None:
    rule = TimeStopExitRule(hold_bars=3)

    tp_level, sl_level = rule.entry_levels(100.0, is_long=True, signal=signal(1, offset=2.5))

    assert tp_level == float("inf")
    # The offset is a distance, so the level follows the actual entry price.
    assert sl_level == pytest.approx(97.5)
    _, short_stop = rule.entry_levels(100.0, is_long=False, signal=signal(1, offset=2.5))
    assert short_stop == pytest.approx(102.5)


def test_entry_levels_require_the_offset_in_the_metadata() -> None:
    rule = TimeStopExitRule()

    with pytest.raises(ValueError, match="stop_offset"):
        rule.entry_levels(100.0, is_long=True, signal=signal(1, offset=None))


def test_a_non_positive_offset_is_rejected() -> None:
    rule = TimeStopExitRule()

    with pytest.raises(ValueError, match="must be positive"):
        rule.entry_levels(100.0, is_long=True, signal=signal(1, offset=0.0))


def test_hold_bars_must_be_positive() -> None:
    with pytest.raises(ValueError, match="hold_bars"):
        TimeStopExitRule(hold_bars=0)


def test_time_exit_fills_at_the_close_of_the_last_held_bar() -> None:
    # Signal at 1, entry at 2, exit at 2 + 3 - 1 = 4.
    candles = flat_path(8)
    trades = run(candles, [signal(1)], exit_rule=TimeStopExitRule(hold_bars=3))

    assert len(trades) == 1
    trade = trades[0]
    assert trade.entry_index == 2
    assert trade.exit_index == 4
    assert trade.exit_reason == "TIME"
    assert trade.exit_type == "TIME"
    assert trade.exit_price == pytest.approx(candles[4].close)


def test_time_exit_is_timestamped_at_the_bar_end() -> None:
    candles = flat_path(8)

    trades = run(
        candles,
        [signal(1)],
        exit_rule=TimeStopExitRule(hold_bars=3),
        bar_duration=timedelta(hours=1),
    )

    assert trades[0].exit_time == candles[4].open_time + timedelta(hours=1)


def test_close_based_stop_fills_at_the_next_open() -> None:
    # Bar 2 (the entry bar) closes below the stop; the fill is bar 3's open.
    candles = make_candles(
        [
            (100.0, 100.5, 99.5, 100.0),  # 0
            (100.0, 100.5, 99.5, 100.0),  # 1: signal
            (100.0, 100.5, 89.0, 89.5),   # 2: entry, closes under the stop
            (88.0, 88.5, 87.5, 88.0),     # 3: stop fills at the open
            (88.0, 88.5, 87.5, 88.0),     # 4
            (88.0, 88.5, 87.5, 88.0),     # 5
        ]
    )

    trades = run(candles, [signal(1, offset=5.0)], exit_rule=TimeStopExitRule(hold_bars=3))

    assert len(trades) == 1
    trade = trades[0]
    assert trade.exit_reason == "SL"
    assert trade.exit_type == "SL"
    assert trade.exit_index == 3
    assert trade.exit_price == pytest.approx(88.0)
    assert trade.exit_time == candles[3].open_time


def test_stop_on_the_last_held_bar_fills_at_that_close() -> None:
    # Waiting for the next open would be an overnight hold, which is forbidden.
    candles = make_candles(
        [
            (100.0, 100.5, 99.5, 100.0),  # 0
            (100.0, 100.5, 99.5, 100.0),  # 1: signal
            (100.0, 100.5, 99.5, 100.0),  # 2: entry
            (100.0, 100.5, 99.5, 100.0),  # 3
            (100.0, 100.5, 94.0, 94.5),   # 4: last held bar, closes under the stop
            (90.0, 90.5, 89.5, 90.0),     # 5: not used
        ]
    )

    trades = run(
        candles,
        [signal(1, offset=5.0)],
        exit_rule=TimeStopExitRule(hold_bars=3),
        bar_duration=timedelta(hours=1),
    )

    assert trades[0].exit_reason == "SL_CLOSE"
    assert trades[0].exit_index == 4
    assert trades[0].exit_price == pytest.approx(94.5)
    assert trades[0].exit_time == candles[4].open_time + timedelta(hours=1)


def test_rule_does_not_close_before_the_entry_bar() -> None:
    candles = flat_path(8)
    rule = TimeStopExitRule(hold_bars=3)
    trades = run(candles, [signal(1)], exit_rule=rule)

    # Nothing happens on the signal bar or on the entry bar's open.
    assert trades[0].entry_index == 2


def test_the_percentage_path_cannot_close_a_rule_trade_early() -> None:
    """A gap through the informational level must not exit before the rule says so."""
    candles = make_candles(
        [
            (100.0, 100.5, 99.5, 100.0),  # 0
            (100.0, 100.5, 99.5, 100.0),  # 1: signal
            (100.0, 100.5, 99.5, 100.0),  # 2: entry, closes above the stop
            (94.0, 100.5, 93.5, 100.0),   # 3: opens below the stop, closes above
            (100.0, 100.5, 99.5, 100.0),  # 4: last held bar
        ]
    )

    trades = run(candles, [signal(1, offset=5.0)], exit_rule=TimeStopExitRule(hold_bars=3))

    trade = trades[0]
    assert trade.exit_reason == "TIME"
    assert trade.exit_index == 4
    assert trade.exit_price == pytest.approx(candles[4].close)


def test_no_entry_on_the_bar_after_the_previous_exit() -> None:
    # The first trade exits at the close of bar 4. A signal on bar 4 would enter
    # at bar 5, one bar after the exit, and must be skipped (ADR-038 п.5).
    candles = flat_path(12)
    signals = [signal(1), signal(4), signal(5)]

    trades = run(candles, signals, exit_rule=TimeStopExitRule(hold_bars=3))

    assert [trade.entry_index for trade in trades] == [2, 6]
    assert trades[0].exit_index == 4


def test_wait_bars_after_exit_zero_allows_the_next_bar() -> None:
    candles = flat_path(12)
    signals = [signal(1), signal(4)]

    trades = run(
        candles, signals, exit_rule=TimeStopExitRule(hold_bars=3, wait_bars_after_exit=0)
    )

    assert [trade.entry_index for trade in trades] == [2, 5]


# ── policy and config ───────────────────────────────────────────────────────


def test_build_exit_rule_rejects_unknown_rules() -> None:
    with pytest.raises(ValueError, match="unknown exit rule"):
        build_exit_rule({"rule": "trailing"}, where="s/1h")


def test_by_rule_policy_levels_never_trigger() -> None:
    policy = ByRuleExitPolicy(TimeStopExitRule(hold_bars=3))

    assert policy.levels(100.0, is_long=True) == (float("inf"), float("-inf"))
    assert policy.levels(100.0, is_long=False) == (float("-inf"), float("inf"))
    assert policy.tp_percent == 0.0
    assert policy.sl_percent == 0.0


def test_by_rule_policy_describes_the_rule_not_percentages() -> None:
    policy = ByRuleExitPolicy(TimeStopExitRule(hold_bars=3), source="tp_sl.json:1h")

    described = policy.describe()

    assert described["mode"] == "by_rule"
    assert described["rule"]["rule"] == "time_stop"
    assert "tp_percent" not in described


def test_shipped_config_resolves_anomaly_reversal_by_rule() -> None:
    policy = resolve_exit_policy(strategy_code="anomaly_reversal", timeframe="1h")

    assert isinstance(policy, ByRuleExitPolicy)
    assert isinstance(policy.exit_rule, TimeStopExitRule)
    assert policy.exit_rule.hold_bars == 3


def test_an_explicit_pair_conflicts_with_a_by_rule_strategy() -> None:
    """Neither side wins silently: percentages cannot replace the frozen rule."""
    with pytest.raises(ExitPolicyConflictError, match="exits by rule"):
        resolve_exit_policy(
            strategy_code="anomaly_reversal",
            timeframe="1h",
            config={"tp_percent": 2.5, "sl_percent": 2.0},
        )


def test_the_conflict_does_not_affect_percent_strategies() -> None:
    policy = resolve_exit_policy(
        strategy_code="sma_crossover",
        timeframe="1h",
        config={"tp_percent": 9.0, "sl_percent": 4.0},
    )

    assert policy.describe()["mode"] == "percent"


def test_mode_for_reports_the_configured_mode() -> None:
    config = load_exit_policies()

    assert config.mode_for("anomaly_reversal") == "by_rule"
    assert config.mode_for("sma_crossover") == "by_timeframe"
    assert config.mode_for("no_such_strategy") is None


def test_anomaly_reversal_on_an_unlisted_timeframe_still_raises() -> None:
    with pytest.raises(MissingExitPolicyError, match="no exit rule"):
        resolve_exit_policy(strategy_code="anomaly_reversal", timeframe="4h")


def test_by_rule_mode_requires_a_known_timeframe(tmp_path: Path) -> None:
    path = tmp_path / "tp_sl.json"
    path.write_text(
        json.dumps(
            {
                "version": "1",
                "strategies": {"s": {"mode": "by_rule", "by_timeframe": {}}},
            }
        ),
        encoding="utf-8",
    )
    clear_exit_policy_cache()

    with pytest.raises(MissingExitPolicyError):
        load_exit_policies(path).for_strategy("s", "1h", None)


def test_by_rule_mode_rejects_a_malformed_rule(tmp_path: Path) -> None:
    path = tmp_path / "tp_sl.json"
    path.write_text(
        json.dumps(
            {
                "version": "1",
                "strategies": {
                    "s": {"mode": "by_rule", "by_timeframe": {"1h": {"rule": "nope"}}}
                },
            }
        ),
        encoding="utf-8",
    )
    clear_exit_policy_cache()

    with pytest.raises(ValueError, match="unknown exit rule"):
        load_exit_policies(path).for_strategy("s", "1h", None)


def test_config_fingerprint_changes_with_the_rule(tmp_path: Path) -> None:
    def write(hold_bars: int) -> ExitPolicyConfig:
        path = tmp_path / f"tp_sl_{hold_bars}.json"
        path.write_text(
            json.dumps(
                {
                    "version": "1",
                    "strategies": {
                        "s": {
                            "mode": "by_rule",
                            "by_timeframe": {
                                "1h": {"rule": "time_stop", "hold_bars": hold_bars}
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        clear_exit_policy_cache()
        return load_exit_policies(path)

    assert write(3).sha256 != write(5).sha256


# ── the default path must not move ──────────────────────────────────────────


def test_exit_rule_none_is_identical_to_the_previous_behaviour() -> None:
    """A missing `exit_rule` argument and an explicit None must agree exactly."""
    candles = make_candles(
        [
            (100.0, 101.0, 99.0, 100.0),
            (100.0, 104.0, 99.0, 103.0),
            (103.0, 106.0, 102.0, 105.0),
            (105.0, 105.5, 101.0, 102.0),
            (102.0, 103.0, 100.0, 101.0),
            (101.0, 101.5, 99.0, 100.0),
        ]
    )
    signals = [signal(0, offset=None), signal(3, offset=None)]

    implicit = TradeSimulator(
        exit_policy=PercentExitPolicy(tp_percent=3.0, sl_percent=2.0),
        sizing=SizingRules(initial_balance=1000.0, position_size_percent=100.0),
        on_close=simple_pnl,
    ).run(candles, signals)
    explicit = run(candles, signals, exit_rule=None, tp=3.0, sl=2.0)

    def fingerprint(trade) -> tuple:
        return (
            trade.entry_index,
            trade.entry_price,
            trade.exit_index,
            trade.exit_price,
            trade.exit_type,
            trade.exit_reason,
            trade.pnl_abs,
        )

    assert [fingerprint(t) for t in implicit] == [fingerprint(t) for t in explicit]


def test_percent_policy_still_has_no_rule() -> None:
    assert PercentExitPolicy(tp_percent=2.0, sl_percent=1.0).exit_rule is None


def test_rule_path_applies_market_costs_to_both_exits() -> None:
    candles = flat_path(8)
    costs = BpsCosts(spread_bps=10.0, slippage_bps=5.0)

    trades = run(
        candles,
        [signal(1)],
        exit_rule=TimeStopExitRule(hold_bars=3),
        costs=costs,
    )

    trade = trades[0]
    # Entry pays half spread + slippage above the open, the exit below the close.
    assert trade.entry_price > candles[2].open
    assert trade.exit_price < candles[4].close
    assert trade.raw_exit_price == pytest.approx(candles[4].close)
