"""Causal level breakout: levels, signals, filters and the exit rule (ADR-054)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.backtest.causality import prefix_invariance_violations
from src.backtest.exit_policy import ByRuleExitPolicy
from src.backtest.exit_rules import LevelStopTakeRule, build_exit_rule
from src.backtest.level_breakout import (
    CausalBand,
    LevelRules,
    build_causal_bands,
    build_causal_levels,
    build_causal_structure,
)
from src.backtest.simulator import SizingRules, TradeSimulator
from src.market_data.models import Candle
from src.strategies.base_strategy import Signal
from src.strategies.level_breakout import LevelBreakoutStrategy
from src.strategies.level_breakout.config import (
    LevelBreakoutConfigError,
    get_default_config,
)
from src.strategies.level_breakout.strategy import LiveNotSupportedError, _bands

START = datetime(2026, 1, 1, 10, 0)
RULES_4H = LevelRules(window=15, min_move_pct=1.5, break_pct=0.3)
WINDOW = 15


def candles_from_closes(closes: list[float]) -> list[Candle]:
    """Bars whose body is the close (a rising bar) or the open (a falling one).

    `open` is the midpoint to the previous close, so on a fall the body stays
    below the top and a peak is a strict maximum on both sides.
    """
    bars: list[Candle] = []
    previous = closes[0]
    for index, close in enumerate(closes):
        open_ = close if index == 0 else (previous + close) / 2.0
        bars.append(
            Candle(
                open_time=START + timedelta(hours=index),
                open=open_,
                high=max(open_, close) * 1.001,
                low=min(open_, close) * 0.999,
                close=close,
                volume=1000,
            )
        )
        previous = close
    return bars


def breakout_series() -> list[Candle]:
    """Rise to 110, fall to 105, then rise through 110 again.

    The body high at bar 20 (110.0) clears every neighbour by more than 1.5%,
    is confirmed at bar 35 (`20 + window`) and is broken on the way up at bar 51.
    """
    up = [100.0 + 0.5 * index for index in range(21)]
    down = [110.0 - 0.25 * step for step in range(1, 21)]
    again = [105.0 + 0.5 * step for step in range(1, 21)]
    return candles_from_closes(up + down + again)


def strategy(timeframe: str = "4h", **overrides: float) -> LevelBreakoutStrategy:
    config = dict(overrides) or None
    return LevelBreakoutStrategy(timeframe, config)


def signal(index: int, **metadata: float) -> Signal:
    return Signal(
        timestamp=START + timedelta(hours=index),
        candle_index=index,
        signal_type="BULLISH",
        price=100.0,
        metadata=dict(metadata),
    )


# ── causal levels ────────────────────────────────────────────────────────────


def test_an_extremum_is_known_only_after_the_window() -> None:
    bars = breakout_series()

    levels = build_causal_levels(bars, RULES_4H)
    highs = [level for level in levels if level.is_high and level.break_index is not None]

    assert highs, "the 110.0 high must become a broken level"
    peak = max(highs, key=lambda level: level.price)
    assert peak.price == pytest.approx(110.0)
    assert peak.last_member_index == 20
    assert peak.confirmed_index == 20 + WINDOW


def test_a_crossing_is_looked_for_only_after_confirmation() -> None:
    bars = breakout_series()

    for level in build_causal_levels(bars, RULES_4H):
        if level.break_index is not None:
            assert level.break_index > level.confirmed_index


def test_no_level_is_built_on_a_short_series() -> None:
    bars = breakout_series()[: 2 * WINDOW + 1]

    assert build_causal_levels(bars, RULES_4H) == []


def test_a_level_keeps_the_points_that_built_it() -> None:
    bars = breakout_series()

    for level in build_causal_levels(bars, RULES_4H):
        assert level.members == len(level.member_points)
        assert level.start_index == level.member_points[0][0]
        assert level.last_member_index == level.member_points[-1][0]


def weekday_candles(closes: list[float]) -> list[Candle]:
    """Bars every 4 hours on weekdays only: a weekend bar is anomalous (ADR-051)."""
    bars: list[Candle] = []
    moment = datetime(2026, 1, 5, 10, 0)  # Monday
    previous = closes[0]
    for index, close in enumerate(closes):
        while moment.weekday() >= 5:
            moment += timedelta(hours=4)
        open_ = close if index == 0 else (previous + close) / 2.0
        bars.append(
            Candle(
                open_time=moment,
                open=open_,
                high=max(open_, close) * 1.001,
                low=min(open_, close) * 0.999,
                close=close,
                volume=1000,
            )
        )
        previous = close
        moment += timedelta(hours=4)
    return bars


def test_close_extrema_join_one_level_and_keep_both_points() -> None:
    up = [100.0 + 0.5 * step for step in range(21)]  # 100 -> 110
    down = [110.0 - 0.25 * step for step in range(1, 21)]  # 109.75 -> 105
    again = [105.0 + 0.245 * step for step in range(1, 21)]  # peak 109.9
    down_again = [109.9 - 0.25 * step for step in range(1, 21)]
    breakout = [105.0 + 0.5 * step for step in range(1, 21)]
    bars = weekday_candles(up + down + again + down_again + breakout)

    joined = [level for level in build_causal_levels(bars, RULES_4H) if level.members > 1]

    assert joined, "two peaks within 0.4% must build one level"
    level = max(joined, key=lambda item: item.price)
    assert level.members == 2
    assert [price for _, price in level.member_points] == [110.0, 109.9]


# ── signals ──────────────────────────────────────────────────────────────────


def test_a_breakout_produces_a_bullish_signal_on_the_breakout_bar() -> None:
    bars = breakout_series()
    levels = build_causal_levels(bars, RULES_4H)
    peak = max(
        (level for level in levels if level.is_high and level.break_index is not None),
        key=lambda level: level.price,
    )

    signals = strategy().detect_signals(bars)

    assert signals, "the breakout of 110.0 must give a signal"
    signal_ = signals[0]
    assert signal_.candle_index == peak.break_index
    assert signal_.signal_type == "BULLISH"
    assert signal_.metadata["level_price"] == pytest.approx(peak.price)


def test_the_stop_sits_at_the_broken_level() -> None:
    bars = breakout_series()

    signals = strategy().detect_signals(bars)

    stop = signals[0].metadata["stop_price"]
    level = signals[0].metadata["level_price"]
    assert stop == pytest.approx(level * (1 - 10.0 / 10_000.0))


def test_the_take_profit_percentage_comes_from_the_timeframe() -> None:
    bars = breakout_series()

    signal_4h = strategy("4h").detect_signals(bars)[0]

    assert signal_4h.metadata["tp_percent"] == pytest.approx(2.5)
    assert strategy("1h").detect_signals(bars)[0].metadata["tp_percent"] == pytest.approx(1.5)
    assert strategy("1d").detect_signals(bars)[0].metadata["tp_percent"] == pytest.approx(4.0)


def test_too_few_candles_give_no_signals() -> None:
    bars = breakout_series()[:20]

    assert strategy().detect_signals(bars) == []


# ── causality ────────────────────────────────────────────────────────────────


def test_prefix_invariance_of_the_signals() -> None:
    """Cutting the series cannot change a signal that was already known."""
    bars = breakout_series()
    full = strategy().detect_signals(bars)
    assert full, "the fixture must produce at least one signal"

    for length in range(strategy().min_candles, len(bars)):
        part = strategy().detect_signals(bars[:length])
        expected = [item for item in full if item.candle_index < length]
        assert [(item.candle_index, item.signal_type) for item in part] == [
            (item.candle_index, item.signal_type) for item in expected
        ]
        for got, want in zip(part, expected, strict=True):
            assert got.metadata["level_price"] == pytest.approx(want.metadata["level_price"])
            assert got.metadata["stop_price"] == pytest.approx(want.metadata["stop_price"])


def test_a_later_member_does_not_rewrite_an_earlier_signal() -> None:
    """A point confirmed after the signal cannot change its price or stop."""
    bars = breakout_series()
    before = strategy().detect_signals(bars)

    tail = candles_from_closes([115.0, 110.5, 115.0, 110.5])
    for index, bar in enumerate(tail):
        bar.open_time = bars[-1].open_time + timedelta(hours=index + 1)
    after = strategy().detect_signals(bars + tail)

    first = [item for item in after if item.candle_index == before[0].candle_index][0]
    assert first.metadata["level_price"] == pytest.approx(before[0].metadata["level_price"])
    assert first.metadata["stop_price"] == pytest.approx(before[0].metadata["stop_price"])


# ── filters ──────────────────────────────────────────────────────────────────


def _band(price: float, *, confirmed: int, broke: int | None = None) -> CausalBand:
    """One version of a band, valid from `confirmed` until it breaks."""
    return CausalBand(
        lo=price,
        hi=price,
        is_high=True,
        members=1,
        confirmed_index=confirmed,
        break_index=broke,
        break_direction=None if broke is None else "up",
    )


def test_a_live_counter_level_within_the_band_blocks_the_entry() -> None:
    bars = candles_from_closes([100.0] * 40)
    bars[20] = Candle(
        open_time=bars[20].open_time, open=100.0, high=100.5, low=99.5, close=100.4, volume=1
    )
    broken = _band(100.0, confirmed=20, broke=20)
    counter = _band(100.3, confirmed=19)  # 0.1% above the close: blocks
    strategy_ = strategy()

    bands = _bands([broken, counter])
    assert strategy_._admit(bars, bands, 0, bands[0], 20, True) is None
    alone = _bands([broken])
    assert strategy_._admit(bars, alone, 0, alone[0], 20, True) is not None


def test_a_counter_level_confirmed_after_the_signal_is_ignored() -> None:
    bars = candles_from_closes([100.0] * 40)
    bars[20] = Candle(
        open_time=bars[20].open_time, open=100.0, high=100.5, low=99.5, close=100.4, volume=1
    )
    broken = _band(100.0, confirmed=20, broke=20)
    future = _band(100.3, confirmed=21)

    bands = _bands([broken, future])
    admitted = strategy()._admit(bars, bands, 0, bands[0], 20, True)

    assert admitted is not None


def test_a_counter_level_below_the_take_profit_caps_it() -> None:
    bars = candles_from_closes([100.0] * 40)
    bars[20] = Candle(
        open_time=bars[20].open_time, open=100.0, high=100.5, low=99.5, close=100.4, volume=1
    )
    broken = _band(100.0, confirmed=20, broke=20)
    counter = _band(101.5, confirmed=19)  # 1.1% above: inside the 2.5% take profit

    bands = _bands([broken, counter])
    admitted = strategy()._admit(bars, bands, 0, bands[0], 20, True)

    assert admitted is not None
    assert admitted.metadata["tp_cap"] == pytest.approx(101.5)


def test_a_band_replaced_before_the_break_does_not_block_it() -> None:
    """A version that ended before the break bar is not a band of that bar."""
    bars = candles_from_closes([100.0] * 40)
    bars[20] = Candle(
        open_time=bars[20].open_time, open=100.0, high=100.5, low=99.5, close=100.4, volume=1
    )
    broken = _band(100.0, confirmed=20, broke=20)
    replaced = CausalBand(
        lo=100.3, hi=100.3, is_high=True, members=2, confirmed_index=19, end_index=20
    )

    bands = _bands([broken, replaced])

    assert strategy()._admit(bars, bands, 0, bands[0], 20, True) is not None


def test_a_band_that_still_held_on_the_break_bar_blocks_it() -> None:
    bars = candles_from_closes([100.0] * 40)
    bars[20] = Candle(
        open_time=bars[20].open_time, open=100.0, high=100.5, low=99.5, close=100.4, volume=1
    )
    broken = _band(100.0, confirmed=20, broke=20)
    still_there = CausalBand(
        lo=100.3, hi=100.3, is_high=True, members=2, confirmed_index=19, end_index=21
    )

    bands = _bands([broken, still_there])

    assert strategy()._admit(bars, bands, 0, bands[0], 20, True) is None


def test_a_chased_breakout_is_skipped() -> None:
    bars = breakout_series()
    # A gap-like jump right after the confirmation: the close is > 1% above 110.
    for index in range(41, len(bars)):
        bars[index] = Candle(
            open_time=bars[index].open_time,
            open=111.0,
            high=112.0,
            low=110.9,
            close=112.0,
            volume=1000,
        )

    assert strategy("4h").detect_signals(bars) == []
    assert strategy("4h", gap_max_pct=10.0).detect_signals(bars) != []


# ── configuration ────────────────────────────────────────────────────────────


def test_the_config_is_one_source_per_timeframe() -> None:
    one_hour = get_default_config("1h")
    four_hours = get_default_config("4h")
    daily = get_default_config("1d")

    assert (one_hour["min_move_pct"], one_hour["break_pct"]) == (0.8, 0.1)
    assert (four_hours["min_move_pct"], four_hours["break_pct"]) == (1.5, 0.3)
    assert (daily["min_move_pct"], daily["break_pct"]) == (2.5, 0.5)
    assert four_hours["take_profit_percent"] == 2.5
    assert four_hours["window"] == WINDOW


def test_an_unknown_timeframe_raises() -> None:
    with pytest.raises(LevelBreakoutConfigError, match="no level thresholds"):
        get_default_config("7m")


def test_the_exit_policy_of_the_strategy_is_the_rule_not_a_pair() -> None:
    described = strategy("4h").exit_policy.describe()

    assert described["mode"] == "by_rule"
    assert described["rule"]["rule"] == "level_split_tp"
    assert "tp_percent" not in described


def test_live_trading_is_blocked() -> None:
    with pytest.raises(LiveNotSupportedError, match="backtest only"):
        strategy().execute_live_trades(None, "SBER", "BBG004730N88")


# ── exit rule ────────────────────────────────────────────────────────────────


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


def run(
    candles: list[Candle],
    signals: list[Signal],
    rule: LevelStopTakeRule,
    *,
    bar_duration: timedelta | None = None,
):
    simulator = TradeSimulator(
        exit_policy=ByRuleExitPolicy(rule),
        sizing=SizingRules(initial_balance=1000.0, position_size_percent=100.0),
        on_close=lambda trade, balance: None,
        exit_rule=rule,
        bar_duration=bar_duration,
    )
    return simulator.run(candles, signals)


def test_build_exit_rule_accepts_the_level_rule() -> None:
    rule = build_exit_rule({"rule": "level_stop_tp"}, where="level_breakout/4h")

    assert isinstance(rule, LevelStopTakeRule)
    assert rule.wait_bars_after_exit == 0


def test_the_rule_builds_the_take_profit_from_the_entry_and_takes_the_stop_as_is() -> None:
    rule = LevelStopTakeRule()
    sig = signal(0, stop_price=99.0, tp_percent=2.5)

    take, stop = rule.entry_levels(100.0, is_long=True, signal=sig)
    assert take == pytest.approx(102.5)
    assert stop == pytest.approx(99.0)

    take_short, stop_short = rule.entry_levels(100.0, is_long=False, signal=sig)
    assert take_short == pytest.approx(97.5)
    assert stop_short == pytest.approx(99.0)


def test_the_rule_caps_the_take_profit_with_a_counter_level() -> None:
    rule = LevelStopTakeRule()
    sig = signal(0, stop_price=99.0, tp_percent=2.5, tp_cap=101.2)

    take, _ = rule.entry_levels(100.0, is_long=True, signal=sig)

    assert take == pytest.approx(101.2)


def test_the_rule_requires_the_stop_and_the_take_profit_in_the_metadata() -> None:
    rule = LevelStopTakeRule()

    with pytest.raises(ValueError, match="stop_price"):
        rule.entry_levels(100.0, is_long=True, signal=signal(0, tp_percent=2.5))
    with pytest.raises(ValueError, match="tp_percent"):
        rule.entry_levels(100.0, is_long=True, signal=signal(0, stop_price=99.0))


def test_the_stop_wins_over_the_take_profit_in_one_bar() -> None:
    candles = make_candles(
        [
            (100.0, 100.5, 99.5, 100.0),  # signal bar
            (100.0, 100.5, 99.5, 100.0),  # entry at the open of this bar
            (100.0, 103.0, 98.0, 101.0),  # both levels touched
        ]
    )
    rule = LevelStopTakeRule()
    sig = signal(0, stop_price=99.0, tp_percent=2.5)

    trades = run(candles, [sig], rule)

    assert len(trades) == 1
    assert trades[0].exit_type == "SL"
    assert trades[0].raw_exit_price == pytest.approx(99.0)


def test_a_gap_below_the_stop_fills_at_the_open() -> None:
    candles = make_candles(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 100.5, 99.5, 100.0),
            (97.0, 97.5, 96.5, 97.0),
        ]
    )
    rule = LevelStopTakeRule()
    sig = signal(0, stop_price=99.0, tp_percent=2.5)

    trades = run(candles, [sig], rule)

    assert trades[0].exit_type == "SL"
    assert trades[0].exit_reason == "GAP"
    assert trades[0].raw_exit_price == pytest.approx(97.0)


def test_the_take_profit_is_a_limit_order_at_its_level() -> None:
    candles = make_candles(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 100.5, 99.5, 100.0),
            (100.5, 103.0, 100.0, 102.5),
        ]
    )
    rule = LevelStopTakeRule()
    sig = signal(0, stop_price=99.0, tp_percent=2.5)

    trades = run(candles, [sig], rule)

    assert trades[0].exit_type == "TP"
    assert trades[0].raw_exit_price == pytest.approx(102.5)


# -- zones -------------------------------------------------------------------


def zone_series() -> list[Candle]:
    """Two close highs that stay separate levels but form one zone.

    The first level keeps two peaks (110.0 and 109.6, 0.36% apart, so a third
    peak cannot join it) and its price is their average, 109.8. The third peak
    at 109.5 is a level of its own: it sits below 109.8, so it breaks nothing,
    and the two level prices are 0.27% apart, so they are one zone.
    """
    up = [100.0 + 0.5 * step for step in range(21)]
    down = [110.0 - 0.25 * step for step in range(1, 21)]
    again = [105.0 + 0.23 * step for step in range(1, 21)]
    down_again = [109.6 - 0.23 * step for step in range(1, 21)]
    third = [105.0 + 0.225 * step for step in range(1, 21)]
    down_third = [109.5 - 0.225 * step for step in range(1, 21)]
    breakout = [105.0 + 0.28 * step for step in range(1, 21)]
    return weekday_candles(
        up + down + again + down_again + third + down_third + breakout
    )


def test_close_levels_become_one_zone_with_their_own_boundaries() -> None:
    levels, zones = build_causal_structure(zone_series(), RULES_4H)

    assert len(zones) == 1, "the two highs must be traded as one band"
    zone = zones[0]
    assert zone.is_high
    assert zone.lo == pytest.approx(109.5)
    assert zone.hi == pytest.approx(109.8)
    assert zone.members == 3
    assert list(zone.member_prices) == pytest.approx([109.5, 109.8])
    inside = [level for level in levels if level.zone_index is not None]
    assert len(inside) == 2
    assert all(level.break_index == zone.break_index for level in inside)


def test_a_zone_gives_one_signal_and_its_stop_sits_behind_the_far_boundary() -> None:
    signals = strategy().detect_signals(zone_series())

    zoned = [item for item in signals if "zone_lo" in item.metadata]
    assert len(zoned) == 1, "a zone is one instrument, not one per level"
    sig = zoned[0]
    assert sig.metadata["zone_lo"] == pytest.approx(109.5)
    assert sig.metadata["zone_hi"] == pytest.approx(109.8)
    assert sig.metadata["level_price"] == pytest.approx(109.8)
    assert sig.metadata["stop_price"] == pytest.approx(109.5 * (1 - 10.0 / 10_000))


def test_the_zones_of_a_prefix_match_the_zones_of_the_whole_series() -> None:
    bars = zone_series()
    _, full = build_causal_structure(bars, RULES_4H)
    assert any(zone.break_index is not None for zone in full)

    for length in range(2 * WINDOW + 2, len(bars)):
        _, part = build_causal_structure(bars[:length], RULES_4H)
        got = [
            (zone.lo, zone.hi, zone.break_index, zone.break_direction)
            for zone in part
            if zone.break_index is not None and zone.break_index < length
        ]
        want = [
            (zone.lo, zone.hi, zone.break_index, zone.break_direction)
            for zone in full
            if zone.break_index is not None and zone.break_index < length
        ]
        assert got == want, f"the prefix of {length} bars changed a zone"


def test_a_level_that_gains_a_member_keeps_the_version_it_had() -> None:
    """The line moves with its members, so the timeline holds both versions."""
    bars = zone_series()

    timeline = build_causal_bands(bars, RULES_4H)

    closed = [band for band in timeline if band.end_index is not None]
    assert closed, "a level that gains a member must close its earlier version"
    assert any(band.zone_id is not None for band in timeline), "the zone has its own band"
    for band in timeline:
        if band.end_index is not None:
            assert band.end_index > band.confirmed_index, "a version cannot end before it starts"
        assert band.break_index is None or band.break_index >= band.confirmed_index


def test_the_signals_of_a_prefix_match_the_signals_of_the_whole_series() -> None:
    """The audit `check_strategy` runs on real candles, on a fixture (ADR-059)."""
    bars = zone_series()
    audited = strategy("4h")

    violations = prefix_invariance_violations(audited, bars, limit=5)

    assert violations == [], [item.describe() for item in violations]
