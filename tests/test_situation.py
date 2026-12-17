"""Merging near body-extrema levels into one line (ADR-042)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from src.market_data.models import Candle
from src.visualization.situation import (
    HIGH,
    LOW,
    BodyExtremum,
    Level,
    build_levels,
    group_levels,
    merge_levels,
    summarize,
)

START = datetime(2026, 11, 9, 9, 0)


def flat(count: int, price: float = 2000.0) -> list[Candle]:
    return [
        Candle(
            open_time=START + timedelta(hours=index),
            open=price,
            high=price,
            low=price,
            close=price,
            volume=1,
        )
        for index in range(count)
    ]


def extremum(index: int, price: float, kind: str = HIGH) -> BodyExtremum:
    return BodyExtremum(
        index=index,
        time=START + timedelta(hours=index),
        price=price,
        kind=kind,
    )


def bullish(index: int, close: float) -> Candle:
    return Candle(
        open_time=START + timedelta(hours=index),
        open=close * 0.99,
        high=close,
        low=close * 0.99,
        close=close,
        volume=1,
    )


def test_two_highs_ten_points_apart_become_one_line():
    levels = [Level(extremum=extremum(0, 2049.0)), Level(extremum=extremum(140, 2051.0))]

    groups = group_levels(levels, tolerance_pct=0.25)

    assert len(groups) == 1
    assert [level.price for level in groups[0]] == [2049.0, 2051.0]


def test_three_highs_inside_the_band_become_one_line():
    levels = [
        Level(extremum=extremum(10, 2030.5)),
        Level(extremum=extremum(60, 2028.5)),
        Level(extremum=extremum(90, 2026.5)),
    ]

    merged = merge_levels(flat(120), levels, tolerance_pct=0.25)

    assert len(merged) == 1
    assert merged[0].price == 2028.5
    assert [item.price for item in merged[0].members] == [2030.5, 2028.5, 2026.5]


def test_band_is_capped_so_a_chain_does_not_drift():
    levels = [
        Level(extremum=extremum(0, 2000.0)),
        Level(extremum=extremum(10, 2004.0)),
        Level(extremum=extremum(20, 2008.0)),
    ]

    groups = group_levels(levels, tolerance_pct=0.25)

    assert [[level.price for level in group] for group in groups] == [
        [2000.0, 2004.0],
        [2008.0],
    ]


def test_high_and_low_a_tick_apart_stay_separate():
    levels = [
        Level(extremum=extremum(0, 2050.0, HIGH)),
        Level(extremum=extremum(5, 2049.5, LOW)),
    ]

    groups = group_levels(levels, tolerance_pct=0.25)

    assert len(groups) == 2


def test_lows_35_points_apart_merge_at_the_default_tolerance():
    levels = [
        Level(extremum=extremum(0, 56.57, LOW)),
        Level(extremum=extremum(100, 56.77, LOW)),
    ]

    assert len(group_levels(levels, tolerance_pct=0.25)) == 2
    merged = merge_levels(flat(120), levels)
    assert len(merged) == 1
    assert merged[0].price == 56.67


def test_zero_tolerance_merges_only_equal_prices():
    levels = [
        Level(extremum=extremum(0, 2050.0)),
        Level(extremum=extremum(10, 2050.0)),
        Level(extremum=extremum(20, 2051.0)),
    ]

    groups = group_levels(levels, tolerance_pct=0.0)

    assert [[level.price for level in group] for group in groups] == [[2050.0, 2050.0], [2051.0]]


def test_break_is_measured_from_the_last_point_of_the_group():
    candles = flat(20)
    candles[5] = bullish(5, 2052.0)  # between the points: a return, not a break
    candles[12] = bullish(12, 2060.0)  # after the last point: the real break
    levels = [Level(extremum=extremum(0, 2049.0)), Level(extremum=extremum(10, 2051.0))]

    merged = merge_levels(candles, levels, tolerance_pct=0.25, break_pct=0.1)

    assert merged[0].price == 2050.0
    assert merged[0].break_index == 12
    assert merged[0].break_price == 2060.0


def test_a_crossing_between_the_points_does_not_break_the_line():
    candles = flat(20)
    candles[5] = bullish(5, 2100.0)
    levels = [Level(extremum=extremum(0, 2049.0)), Level(extremum=extremum(10, 2051.0))]

    merged = merge_levels(candles, levels, tolerance_pct=0.25, break_pct=0.1)

    assert merged[0].alive


def test_single_level_survives_the_merge_unchanged():
    candles = flat(20)
    candles[8] = bullish(8, 2100.0)
    raw = build_levels(candles, [extremum(0, 2049.0)], break_pct=0.1)

    merged = merge_levels(candles, raw, tolerance_pct=0.25, break_pct=0.1)

    assert len(merged) == 1
    assert merged[0].price == raw[0].price
    assert merged[0].break_index == raw[0].break_index
    assert merged[0].break_price == raw[0].break_price


def test_merged_levels_are_sorted_by_their_left_end():
    levels = [
        Level(extremum=extremum(50, 2051.0)),
        Level(extremum=extremum(0, 2049.0)),
        Level(extremum=extremum(10, 1984.0, LOW)),
    ]

    merged = merge_levels(flat(60), levels, tolerance_pct=0.25)

    assert [level.start_index for level in merged] == [0, 10]


def test_summary_counts_lines_and_points_separately():
    levels = [
        Level(extremum=extremum(0, 2049.0)),
        Level(extremum=extremum(10, 2051.0)),
        Level(extremum=extremum(20, 1984.0, LOW)),
    ]

    merged = merge_levels(flat(30), levels, tolerance_pct=0.25)
    summary = summarize(merged)

    assert summary["levels"] == 2
    assert summary["points"] == 3
    assert summary["highs"] == 1
    assert summary["lows"] == 1


def test_level_members_is_the_single_extremum():
    level = Level(extremum=extremum(0, 2049.0))

    assert level.members == (level.extremum,)
    assert summarize([level])["points"] == 1


def test_negative_tolerance_is_rejected():
    with pytest.raises(ValueError):
        group_levels([Level(extremum=extremum(0, 2049.0))], tolerance_pct=-1.0)


def test_points_far_apart_in_time_do_not_merge_even_at_the_same_price():
    # GAZP 1d: high 130.89 on 30.08.2024 and 130.53 on 18.12.2025 sit 0.27%
    # apart, but 392 bars apart. Merged, they drew one line over 462 bars
    # crossed 51 times.
    levels = [
        Level(extremum=extremum(0, 130.89)),
        Level(extremum=extremum(392, 130.53)),
    ]

    groups = group_levels(levels, tolerance_pct=0.4, max_span_bars=150)

    # Groups come out sorted by price, one point each.
    assert [[level.price for level in group] for group in groups] == [[130.53], [130.89]]


def test_points_inside_the_span_limit_still_merge():
    levels = [
        Level(extremum=extremum(0, 130.89)),
        Level(extremum=extremum(150, 130.53)),
    ]

    groups = group_levels(levels, tolerance_pct=0.4, max_span_bars=150)

    assert len(groups) == 1
    assert [level.price for level in groups[0]] == [130.53, 130.89]


def test_negative_span_limit_is_rejected():
    with pytest.raises(ValueError):
        group_levels([Level(extremum=extremum(0, 2049.0))], max_span_bars=-1)


def test_merged_level_reports_its_kind_and_ends():
    candles = flat(20)
    merged = merge_levels(
        candles,
        [Level(extremum=extremum(0, 1984.0, LOW)), Level(extremum=extremum(6, 1983.0, LOW))],
        tolerance_pct=0.25,
    )

    level = merged[0]
    assert level.kind == LOW
    assert level.is_high is False
    assert level.start_index == 0
    assert level.last_index == 6
    assert level.start_time == START
    assert replace(level, price=1.0).price == 1.0
