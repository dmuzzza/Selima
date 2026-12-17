"""Screening audit: condition matrix, excursions, exit grid (ADR-048)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.market_data.models import Candle
from src.visualization.pattern_audit import (
    CONDITIONS,
    audit,
    bar_features,
    build_cases,
    exit_grid,
    exit_timing,
    inversion_rows,
    macd,
    measure_excursion,
    mirror_plan,
    open_fate,
    percentile,
    random_baseline,
    summarize_excursions,
)
from src.visualization.patterns import BEAR, BULL
from src.visualization.trade_plan import SL, TP, TradePlan, walk_exit

START = datetime(2026, 11, 16, 10, 0)


def candle(index: int, open_: float, close: float, high: float, low: float, volume: int = 100):
    return Candle(
        open_time=START + timedelta(hours=index),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
    )


def plan(
    *,
    direction: str = BULL,
    signal_index: int = 1,
    entry_index: int | None = 2,
    entry_price: float | None = 100.0,
    stop: float = 99.0,
    take: float = 102.0,
    exit_kind: str = SL,
    result_pct: float | None = -1.0,
    result_r: float | None = -1.0,
    bars_held: int = 1,
    name: str = "hammer",
) -> TradePlan:
    return TradePlan(
        name=name,
        direction=direction,
        signal_index=signal_index,
        entry_index=entry_index,
        entry_price=entry_price,
        stop=stop,
        take=take,
        exit_index=3,
        exit_price=99.0,
        exit_kind=exit_kind,
        bars_held=bars_held,
        days=0.1,
        result_pct=result_pct,
        result_r=result_r,
    )


# ── indicators ─────────────────────────────────────────────────────────────


def test_macd_line_and_signal_are_none_during_the_warmup():
    values = [float(value) for value in range(40)]
    line, signal = macd(values)
    assert len(line) == len(values)
    assert all(value is None for value in line[:25])
    assert line[25] is not None
    assert signal[-1] is not None


def test_macd_hist_is_positive_when_price_accelerates_up():
    values = [100.0 + index * index for index in range(60)]
    line, signal = macd(values)
    assert line[-1] is not None and signal[-1] is not None
    assert line[-1] > signal[-1]


def test_volume_ratio_compares_against_the_previous_bars_only():
    volumes = [100] * 30 + [300]
    candles = [
        candle(index, 100.0, 100.0, 100.5, 99.5, volume=volume)
        for index, volume in enumerate(volumes)
    ]
    features = bar_features(candles)
    assert features[29].volume_ratio_30 is None  # not enough history
    assert features[30].volume_ratio_30 == pytest.approx(3.0)


def test_ema_side_and_macd_flags_are_read_from_the_bar():
    candles = [
        candle(index, 100.0 + index, 100.0 + index, 101.0 + index, 99.0 + index)
        for index in range(220)
    ]
    features = bar_features(candles)
    last = features[-1]
    assert last.ema100 is not None and last.ema200 is not None
    assert last.close > last.ema100 > last.ema200
    assert last.macd_hist is not None


# ── matrix ─────────────────────────────────────────────────────────────────


def test_row_shares_count_only_closed_trades():
    candles = [candle(index, 100.0, 100.0, 101.0, 99.0) for index in range(5)]
    plans = [
        plan(exit_kind=SL, result_pct=-1.0, result_r=-1.0),
        plan(exit_kind=TP, result_pct=2.0, result_r=2.0),
        plan(exit_kind="open", result_pct=None, result_r=None),
    ]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    rows = audit(cases, BULL, min_trades=1)
    total = rows[0]
    assert total.trades == 3
    assert total.closed == 2
    assert total.stopped == 1
    assert total.taken == 1
    assert total.unfinished == 1
    assert total.sl_share == pytest.approx(0.5)
    assert total.tp_share == pytest.approx(0.5)
    assert total.open_share == pytest.approx(1 / 3)
    assert total.mean_pct == pytest.approx(0.5)
    assert total.expectancy == pytest.approx(0.5)


def test_audit_keeps_long_and_short_apart():
    candles = [candle(index, 100.0, 100.0, 101.0, 99.0) for index in range(5)]
    plans = [plan(direction=BULL), plan(direction=BEAR, stop=101.0)]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    assert audit(cases, BULL, min_trades=1)[0].trades == 1
    assert audit(cases, BEAR, min_trades=1)[0].trades == 1


def test_rows_below_the_floor_are_marked_small():
    candles = [candle(index, 100.0, 100.0, 101.0, 99.0) for index in range(5)]
    cases = build_cases(candles, [plan()], ticker="SBER", timeframe="1h")
    rows = audit(cases, BULL, min_trades=30)
    assert all(row.small for row in rows)


def test_conditions_read_the_signal_bar_features():
    candles = [
        candle(index, 100.0 + index, 100.0 + index, 101.0 + index, 99.0 + index)
        for index in range(220)
    ]
    plans = [plan(signal_index=200, entry_index=201, entry_price=300.0, stop=299.0)]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    rows = {row.label: row for row in audit(cases, BULL, min_trades=1)}
    # Price rises the whole slice: above both averages, MACD positive.
    assert rows["цена выше EMA 100"].trades == 1
    assert rows["цена выше EMA 200"].trades == 1
    assert rows["EMA 100 выше EMA 200"].trades == 1
    assert rows["MACD выше нуля"].trades == 1
    assert "цена ниже EMA 100" not in rows


def test_every_condition_is_declared_once():
    keys = [condition.key for condition in CONDITIONS]
    assert len(keys) == len(set(keys))
    labels = [condition.label for condition in CONDITIONS]
    assert len(labels) == len(set(labels))


# ── excursions ─────────────────────────────────────────────────────────────


def test_excursion_sees_a_target_reached_before_the_stop():
    candles = [
        candle(0, 100.0, 100.0, 100.5, 99.5),
        candle(1, 100.0, 100.0, 100.5, 99.5),
        candle(2, 100.0, 100.0, 100.2, 99.9),
        candle(3, 100.0, 101.0, 101.5, 99.8),  # +1.5R, -0.2R
        candle(4, 100.0, 100.0, 100.2, 98.9),  # -1.1R
    ]
    excursion = measure_excursion(candles, 2, risk=1.0, long=True, max_bars=10)
    assert excursion is not None
    assert excursion.mfe_r == pytest.approx(1.5)
    assert excursion.mae_r == pytest.approx(1.1)
    assert excursion.reached_1r_first is True
    assert excursion.reached_2r_first is False


def test_excursion_sees_a_price_that_only_goes_against():
    candles = [
        candle(0, 100.0, 100.0, 100.5, 99.5),
        candle(1, 100.0, 100.0, 100.5, 99.5),
        candle(2, 100.0, 100.0, 100.1, 99.9),
        candle(3, 100.0, 99.0, 100.0, 98.8),
        candle(4, 99.0, 98.0, 99.0, 97.5),
    ]
    excursion = measure_excursion(candles, 2, risk=1.0, long=True, max_bars=10)
    assert excursion is not None
    assert excursion.reached_1r_first is False
    assert excursion.mfe_r < 0.5
    assert excursion.mae_r > 1.0


def test_excursion_of_a_short_is_mirrored():
    candles = [
        candle(0, 100.0, 100.0, 100.5, 99.5),
        candle(1, 100.0, 100.0, 100.5, 99.5),
        candle(2, 100.0, 100.0, 100.2, 99.9),
        candle(3, 100.0, 99.0, 100.0, 98.6),
    ]
    excursion = measure_excursion(candles, 2, risk=1.0, long=False, max_bars=10)
    assert excursion is not None
    assert excursion.mfe_r == pytest.approx(1.4)
    assert excursion.reached_1r_first is True


def test_excursion_needs_a_positive_risk_and_a_next_bar():
    candles = [candle(0, 100.0, 100.0, 101.0, 99.0)]
    assert measure_excursion(candles, 0, risk=1.0, long=True, max_bars=5) is None
    candles = [candle(0, 100.0, 100.0, 101.0, 99.0), candle(1, 100.0, 100.0, 101.0, 99.0)]
    assert measure_excursion(candles, 0, risk=0.0, long=True, max_bars=5) is None


def test_summary_reports_the_reached_first_share():
    candles = [
        candle(0, 100.0, 100.0, 100.5, 99.5),
        candle(1, 100.0, 100.0, 100.5, 99.5),
        candle(2, 100.0, 100.0, 100.2, 99.9),
        candle(3, 100.0, 101.0, 101.5, 99.8),
    ]
    cases = build_cases(candles, [plan()], ticker="SBER", timeframe="1h")
    summary = summarize_excursions(cases, BULL, max_bars=10)
    assert summary["trades"] == 1
    assert summary["reached_1r_first"] == 1


def test_percentile_interpolates():
    values = [1.0, 2.0, 3.0, 4.0]
    assert percentile(values, 0.0) == 1.0
    assert percentile(values, 0.5) == pytest.approx(2.5)
    assert percentile(values, 1.0) == 4.0
    assert percentile([], 0.5) == 0.0


# ── exit grid ──────────────────────────────────────────────────────────────


def test_walk_exit_without_levels_exits_at_the_cap():
    candles = [candle(index, 100.0, 100.0, 101.0, 99.0) for index in range(10)]
    index, price, kind = walk_exit(candles, 2, None, None, True, 3)
    assert index == 5
    assert price == pytest.approx(100.0)
    assert kind == "open"


def test_walk_exit_with_a_stop_only():
    candles = [
        candle(0, 100.0, 100.0, 101.0, 99.0),
        candle(1, 100.0, 100.0, 101.0, 99.0),
        candle(2, 100.0, 100.0, 100.5, 99.5),
        candle(3, 100.0, 98.0, 100.0, 97.0),
    ]
    index, price, kind = walk_exit(candles, 2, 98.0, None, True, 5)
    assert (index, price, kind) == (3, 98.0, SL)


def test_grid_holds_a_cell_per_pair_and_a_time_exit():
    candles = [
        candle(index, 100.0, 100.0, 100.2, 99.8) for index in range(60)
    ]
    plans = [plan(signal_index=20, entry_index=21, entry_price=100.0, stop=99.0)]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    cells = exit_grid(cases, sl_multiples=(1.0,), tp_multiples=(2.0,), max_bars=10)
    keys = {(cell.sl_multiple, cell.tp_multiple) for cell in cells}
    assert keys == {(1.0, 2.0), (1.0, None), (None, None)}
    assert all(cell.trades == 1 for cell in cells)


def test_grid_skips_cases_without_atr():
    candles = [candle(index, 100.0, 100.0, 100.2, 99.8) for index in range(3)]
    cases = build_cases(candles, [plan()], ticker="SBER", timeframe="1h")
    assert exit_grid(cases, max_bars=5) == []


# ── open trades ────────────────────────────────────────────────────────────


def test_open_fate_reports_an_empty_set():
    candles = [candle(index, 100.0, 100.0, 100.2, 99.8) for index in range(5)]
    cases = build_cases(candles, [plan(exit_kind=TP)], ticker="SBER", timeframe="1h")
    assert open_fate(cases, max_bars=5, extension=10)["trades"] == 0


# ── win rate over every trade ──────────────────────────────────────────────


def test_win_all_share_keeps_unfinished_trades_with_a_result():
    candles = [candle(index, 100.0, 100.0, 101.0, 99.0) for index in range(5)]
    plans = [
        plan(exit_kind=TP, result_pct=2.0),
        plan(exit_kind=SL, result_pct=-1.0),
        plan(exit_kind="open", result_pct=0.5),
    ]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    total = audit(cases, BULL, min_trades=1)[0]
    assert total.win_all_share == pytest.approx(2 / 3)
    # The closed-only split still ignores the unfinished trade.
    assert total.sl_share == pytest.approx(0.5)


# ── inversion ──────────────────────────────────────────────────────────────


def flat(index: int, high: float = 100.4, low: float = 99.6) -> Candle:
    return candle(index, 100.0, 100.0, high, low)


def test_mirror_plan_reflects_levels_around_the_entry():
    candles = [flat(index) for index in range(6)]
    mirrored = mirror_plan(plan(entry_index=2, entry_price=100.0, stop=99.0), candles, max_bars=3)
    assert mirrored is not None
    assert mirrored.direction == BEAR
    assert mirrored.stop == pytest.approx(101.0)
    assert mirrored.take == pytest.approx(98.0)
    assert mirrored.entry_price == pytest.approx(100.0)
    assert mirrored.exit_kind == "open"


def test_mirror_plan_turns_a_stopped_long_into_a_winning_short():
    candles = [
        flat(0),
        flat(1),
        flat(2),
        candle(3, 100.0, 98.5, 100.4, 97.9),
        flat(4),
    ]
    long_plan = plan(entry_index=2, entry_price=100.0, stop=99.0)
    assert long_plan.entry_index is not None
    long_index, _, long_kind = walk_exit(
        candles, long_plan.entry_index, long_plan.stop, long_plan.take, True, 3
    )
    assert long_index == 3
    assert long_kind == SL
    mirrored = mirror_plan(long_plan, candles, max_bars=3)
    assert mirrored is not None
    assert mirrored.exit_kind == TP
    assert mirrored.result_pct == pytest.approx(2.0)
    assert mirrored.result_r == pytest.approx(2.0)


def test_mirror_plan_needs_an_entry_and_a_target():
    candles = [flat(index) for index in range(6)]
    assert mirror_plan(plan(entry_index=None, entry_price=None), candles, 3) is None
    assert mirror_plan(plan(stop=100.0), candles, 3) is None


def test_inversion_rows_compare_both_sides_per_formation():
    candles = [
        flat(0),
        flat(1),
        flat(2),
        candle(3, 100.0, 98.5, 100.4, 97.9),
        flat(4),
        flat(5),
    ]
    plans = [
        plan(entry_index=2, entry_price=100.0, stop=99.0, name="hammer"),
        plan(entry_index=2, entry_price=100.0, stop=99.0, name="hammer"),
    ]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    rows = inversion_rows(cases, BULL, min_trades=1, max_bars=3)
    assert len(rows) == 1
    assert rows[0].label == "hammer"
    assert rows[0].trades == 2
    assert rows[0].exp_as_is == pytest.approx(-1.0)
    assert rows[0].exp_mirror == pytest.approx(2.0)
    assert rows[0].win_mirror == pytest.approx(1.0)


# ── exit timing ────────────────────────────────────────────────────────────


def test_exit_timing_separates_immediate_stops_from_late_ones():
    candles = [flat(index) for index in range(6)]
    plans = [
        plan(exit_kind=SL, bars_held=1),
        plan(exit_kind=SL, bars_held=5),
        plan(exit_kind=TP, bars_held=2),
        plan(exit_kind="open", bars_held=30),
    ]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    timing = exit_timing(cases, BULL, max_bars=30)
    assert timing["tp"] == 1
    assert timing["sl"] == 2
    assert timing["open"] == 1
    assert timing["sl_within_1"] == pytest.approx(0.5)
    assert timing["sl_within_3"] == pytest.approx(0.5)
    assert timing["sl_within_5"] == pytest.approx(1.0)
    assert timing["tp_within_5"] == pytest.approx(1.0)
    assert timing["sl_median_bars"] == pytest.approx(3.0)


# ── noise floor ────────────────────────────────────────────────────────────


def test_random_baseline_is_deterministic_and_bounded():
    candles = [
        candle(index, 100.0 + index % 3, 100.0 + index % 3, 100.6 + index % 3, 99.4 + index % 3)
        for index in range(40)
    ]
    plans = [
        plan(signal_index=5, entry_index=6, entry_price=101.0, stop=100.0),
        plan(signal_index=10, entry_index=11, entry_price=101.0, stop=100.0),
    ]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    first = random_baseline(cases, BULL, trials=10, seed=3, max_bars=5)
    second = random_baseline(cases, BULL, trials=10, seed=3, max_bars=5)
    assert first == second
    assert first["trials"] == 10
    assert first["trades_per_trial"] == 2
    assert 0.0 <= float(first["win_median"]) <= 1.0
    assert float(first["win_p10"]) <= float(first["win_median"]) <= float(first["win_p90"])


def test_random_baseline_keeps_the_target_on_the_right_side_for_shorts():
    # A rising series must not turn random shorts into winners: a target above
    # the entry would do exactly that.
    candles = [
        candle(index, 100.0 + index, 101.0 + index, 101.5 + index, 99.5 + index)
        for index in range(40)
    ]
    plans = [
        plan(
            direction=BEAR,
            signal_index=5,
            entry_index=6,
            entry_price=106.0,
            stop=107.0,
            take=104.0,
        )
    ]
    cases = build_cases(candles, plans, ticker="SBER", timeframe="1h")
    baseline = random_baseline(cases, BEAR, trials=20, seed=5, max_bars=5)
    assert float(baseline["win_median"]) <= 0.2
    assert float(baseline["mean_pct_median"]) < 0.0


def test_random_baseline_without_cases_reports_zero():
    assert random_baseline([], BULL, trials=5, max_bars=5)["trials"] == 0
