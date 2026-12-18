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
    find_body_extrema,
    group_levels,
    is_anomalous_bar,
    is_flat_bar,
    merge_levels,
    restore_extrema,
    restore_levels,
    summarize,
    trading_candles,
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


def bearish(index: int, close: float) -> Candle:
    return Candle(
        open_time=START + timedelta(hours=index),
        open=close * 1.01,
        high=close * 1.01,
        low=close,
        close=close,
        volume=1,
    )


def body_bar(index: int, price: float, *, source: int | None = 1) -> Candle:
    """A weekday bar whose body is exactly `price` (high/low slightly wider)."""
    return Candle(
        open_time=START + timedelta(hours=index),
        open=price,
        high=price * 1.001,
        low=price * 0.999,
        close=price,
        volume=100,
        candle_source=source,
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
    candles[12] = bullish(12, 2060.0)  # after the last point: the real break
    levels = [Level(extremum=extremum(0, 2049.0)), Level(extremum=extremum(10, 2051.0))]

    merged = merge_levels(candles, levels, tolerance_pct=0.25, break_pct=0.1)

    assert len(merged) == 1
    assert merged[0].price == 2050.0
    assert merged[0].break_index == 12
    assert merged[0].break_price == 2060.0


def test_a_crossing_between_the_points_closes_the_line_and_starts_a_new_one():
    # MGNT 1h low 1779: the first point (29.10 18:00) is crossed on 03.11,
    # the second point (05.11 07:00) is a new line, not a continuation.
    candles = flat(30)
    candles[5] = bearish(5, 1970.0)  # crossing of the 2049 line between points
    candles[20] = bearish(20, 1960.0)  # crossing of the new 2051 line
    levels = [
        Level(extremum=extremum(0, 2049.0, LOW)),
        Level(extremum=extremum(10, 2051.0, LOW)),
    ]

    merged = merge_levels(candles, levels, tolerance_pct=0.25, break_pct=0.1)

    assert len(merged) == 2
    assert merged[0].price == 2049.0
    assert merged[0].break_index == 5
    assert merged[1].price == 2051.0
    assert merged[1].start_index == 10
    assert merged[1].break_index == 20


def test_a_return_between_the_points_without_a_crossing_keeps_the_group():
    candles = flat(20)
    candles[5] = Candle(
        open_time=START + timedelta(hours=5),
        open=2052.0,
        high=2052.0,
        low=2048.0,
        close=2048.0,  # touches the level from above, closes back below it
        volume=1,
    )
    levels = [Level(extremum=extremum(0, 2049.0)), Level(extremum=extremum(10, 2051.0))]

    merged = merge_levels(candles, levels, tolerance_pct=0.25, break_pct=0.1)

    assert len(merged) == 1
    assert merged[0].price == 2050.0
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

    # Groups come out in time order, one point each.
    assert [[level.price for level in group] for group in groups] == [[130.89], [130.53]]


def test_a_point_of_another_band_does_not_split_the_group():
    # MGNT 1h: low 1759.5 (27.10 09:00) and 1760.5 (03.11 13:00) are 0.06%
    # and 137 bars apart, but a 1779 low in between split them while points
    # were walked strictly by time (ADR-053).
    levels = [
        Level(extremum=extremum(0, 1759.5, LOW)),
        Level(extremum=extremum(60, 1779.0, LOW)),
        Level(extremum=extremum(137, 1760.5, LOW)),
    ]

    groups = group_levels(levels, tolerance_pct=0.4, max_span_bars=150)

    assert [[level.price for level in group] for group in groups] == [
        [1759.5, 1760.5],
        [1779.0],
    ]


def test_points_inside_the_span_limit_still_merge():
    levels = [
        Level(extremum=extremum(0, 130.89)),
        Level(extremum=extremum(150, 130.53)),
    ]

    groups = group_levels(levels, tolerance_pct=0.4, max_span_bars=150)

    assert len(groups) == 1
    assert [level.price for level in groups[0]] == [130.89, 130.53]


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


def test_flat_auction_bar_is_anomalous():
    # 06:00 MSK on 1h: one price for the whole hour (ADR-051).
    flat_bar = Candle(
        open_time=START,
        open=1531.5,
        high=1531.5,
        low=1531.5,
        close=1531.5,
        volume=3000,
        candle_source=1,
    )

    assert is_flat_bar(flat_bar)
    assert is_anomalous_bar(flat_bar)


def test_weekend_bar_is_anomalous():
    saturday = Candle(
        open_time=datetime(2026, 11, 14, 19, 0),
        open=1740.0,
        high=1769.0,
        low=1740.0,
        close=1755.0,
        volume=147,
        candle_source=1,
    )

    assert is_anomalous_bar(saturday)


def test_holiday_dealer_session_bar_is_not_anomalous():
    # 04.11.2026 is a weekday holiday: `candle_source == 2` marks the dealer
    # session, which trades with a real volume (ADR-053).
    holiday = Candle(
        open_time=START,
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1497,
        candle_source=2,
    )

    assert not is_anomalous_bar(holiday)


def test_normal_weekday_bar_is_not_anomalous():
    assert not is_anomalous_bar(body_bar(0, 100.0))


def test_flat_auction_bar_does_not_become_a_body_low():
    candles: list[Candle] = []
    for index in range(40):
        if index < 20:
            price = 100.0 - 0.5 * index
        elif index == 20:
            # Flat auction bar far below the market: the MGNT 1h 22.09 06:00 case.
            candles.append(
                Candle(
                    open_time=START + timedelta(hours=index),
                    open=80.0,
                    high=80.0,
                    low=80.0,
                    close=80.0,
                    volume=3000,
                    candle_source=1,
                )
            )
            continue
        else:
            price = 90.5 + 0.5 * (index - 20)
        candles.append(body_bar(index, price))

    full = find_body_extrema(candles, window=5, min_move_pct=0.8)
    trading, _ = trading_candles(candles)
    clean = find_body_extrema(trading, window=5, min_move_pct=0.8)

    assert 80.0 in [item.price for item in full if not item.is_high]
    assert 80.0 not in [item.price for item in clean if not item.is_high]
    assert min(item.price for item in clean if not item.is_high) == 90.5


def test_weekend_bar_does_not_break_a_level():
    candles: list[Candle] = [body_bar(index, 100.0) for index in range(20)]
    # A weekend spike far above the level: MGNT 1h 18.10.2026 19:00, inverted.
    candles[15] = Candle(
        open_time=datetime(2026, 11, 14, 19, 0),
        open=100.0,
        high=120.0,
        low=100.0,
        close=120.0,
        volume=147,
        candle_source=1,
    )
    root = extremum(5, 100.0)

    full = build_levels(candles, [root], break_pct=0.1)
    trading, _ = trading_candles(candles)
    clean = build_levels(trading, [root], break_pct=0.1)

    assert full[0].break_index == 15
    assert clean[0].alive


def test_restored_indexes_point_to_the_original_bars():
    candles: list[Candle] = []
    for index in range(30):
        if index <= 9:
            price = 100.0 + index
        elif index <= 19:
            price = 110.0 - (index - 9)
        else:
            price = 100.0 + (index - 19) * 2
        candles.append(body_bar(index, price))
    # Index 5 is a weekend bar, index 12 is a flat auction bar.
    candles[5] = replace(candles[5], open_time=datetime(2026, 11, 14, 12, 0))
    candles[12] = Candle(
        open_time=candles[12].open_time,
        open=107.0,
        high=107.0,
        low=107.0,
        close=107.0,
        volume=10,
        candle_source=1,
    )
    candles[25] = bullish(25, 112.0)

    trading, index_map = trading_candles(candles)
    raw_extrema = find_body_extrema(trading, window=5, min_move_pct=0.5)
    extrema = restore_extrema(raw_extrema, index_map)
    merged = merge_levels(
        trading,
        build_levels(trading, raw_extrema, break_pct=0.1),
        tolerance_pct=0.4,
        break_pct=0.1,
    )
    levels = restore_levels(merged, index_map)

    assert index_map == [i for i in range(30) if i not in (5, 12)]
    # Bodies 9 and 10 are equal (109): a flat top is one extremum (ADR-042).
    assert [(item.index, item.price) for item in extrema] == [(9, 109.0), (19, 100.0)]
    assert len(levels) == 2
    high = next(item for item in levels if item.is_high)
    low = next(item for item in levels if not item.is_high)
    assert high.start_index == 9
    assert high.break_index == 25
    assert high.break_price == 112.0
    assert not is_anomalous_bar(candles[high.break_index])
    assert low.start_index == 19
    assert low.alive
