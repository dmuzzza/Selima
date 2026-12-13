"""Consolidation zones: edges, touches, balance, break, dedupe, prune."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.market_data.models import Candle
from src.visualization.situation import HIGH, LOW, BodyExtremum
from src.visualization.zones import (
    ALIVE,
    DOWN,
    UP,
    ConsolidationZone,
    dedupe,
    find_zones,
    prune,
    select_zones,
    summarize,
)

START = datetime(2026, 11, 1, 9, 0)


def bar(index: int, open_: float, close: float, *, high: float | None = None, low: float | None = None) -> Candle:
    return Candle(
        open_time=START + timedelta(hours=index),
        open=open_,
        high=high if high is not None else max(open_, close),
        low=low if low is not None else min(open_, close),
        close=close,
        volume=1,
    )


def ext(index: int, price: float, kind: str) -> BodyExtremum:
    return BodyExtremum(
        index=index,
        time=START + timedelta(hours=index),
        price=price,
        kind=kind,
    )


def box_bars(count: int = 30, top: float = 100.0, bottom: float = 94.0) -> list[Candle]:
    """Bars that alternate between the two edges of the band."""
    bars: list[Candle] = []
    for index in range(count):
        if index % 2 == 0:
            bars.append(bar(index, bottom, top))
        else:
            bars.append(bar(index, top, bottom))
    return bars


def test_a_band_tested_from_both_sides_is_a_zone():
    candles = box_bars(30)
    candles[29] = bar(29, 96.0, 105.0)  # break up

    zones = find_zones(candles, [ext(0, 100.0, HIGH), ext(1, 94.0, LOW)], break_pct=0.1)

    assert len(zones) == 1
    zone = zones[0]
    assert zone.top == 100.0
    assert zone.bottom == 94.0
    assert zone.start == 0
    assert zone.end == 29
    assert zone.broken == UP
    assert zone.touches_top >= 3
    assert zone.touches_bottom >= 3


def test_a_wide_band_is_not_a_zone():
    candles = box_bars(30, top=110.0, bottom=90.0)

    zones = find_zones(
        candles, [ext(0, 110.0, HIGH), ext(1, 90.0, LOW)], break_pct=0.1, max_width_pct=7.0
    )

    assert zones == []


def test_a_band_touched_too_rarely_is_not_a_zone():
    candles = [bar(index, 96.0, 96.0) for index in range(30)]
    candles[29] = bar(29, 96.0, 105.0)

    zones = find_zones(candles, [ext(0, 100.0, HIGH), ext(1, 94.0, LOW)], break_pct=0.1)

    assert zones == []


def test_a_trend_with_one_pullback_is_not_a_zone():
    """The top is tested on every bar, the bottom on three: a downtrend."""
    candles = [bar(index, 99.0, 100.0) for index in range(30)]
    for index in (5, 6, 7):
        candles[index] = bar(index, 99.0, 94.0)
    candles[29] = bar(29, 96.0, 105.0)

    zones = find_zones(candles, [ext(0, 100.0, HIGH), ext(5, 94.0, LOW)], break_pct=0.1)

    assert zones == []


def test_break_down_ends_the_zone():
    candles = box_bars(30)
    candles[20] = bar(20, 95.0, 85.0)

    zones = find_zones(candles, [ext(0, 100.0, HIGH), ext(1, 94.0, LOW)], break_pct=0.1)

    assert zones[0].end == 20
    assert zones[0].broken == DOWN


def test_a_zone_without_a_break_is_alive():
    candles = box_bars(30)

    zones = find_zones(candles, [ext(0, 100.0, HIGH), ext(1, 94.0, LOW)], break_pct=0.1)

    assert zones[0].end == 29
    assert zones[0].broken == ALIVE
    assert zones[0].alive is True


def test_break_inside_the_band_before_both_edges_formed_does_not_count():
    """A crossing between the two extrema is a return, not a break."""
    candles = box_bars(30)
    candles[3] = bar(3, 96.0, 105.0)
    candles[20] = bar(20, 96.0, 106.0)

    zones = find_zones(candles, [ext(0, 100.0, HIGH), ext(10, 94.0, LOW)], break_pct=0.1)

    assert zones[0].end == 20


def test_width_pct_and_bars_are_reported():
    candles = box_bars(30)

    zone = find_zones(candles, [ext(0, 100.0, HIGH), ext(1, 94.0, LOW)], break_pct=0.1)[0]

    assert zone.width_pct == pytest.approx(6.0)
    assert zone.bars == 30
    assert zone.touches == min(zone.touches_top, zone.touches_bottom)


def test_dedupe_keeps_one_copy_of_the_same_box():
    zone = ConsolidationZone(
        start=0, end=20, top=100.0, bottom=94.0,
        top_ext=ext(0, 100.0, HIGH), bottom_ext=ext(1, 94.0, LOW),
        touches_top=5, touches_bottom=5,
    )
    twin = ConsolidationZone(
        start=1, end=21, top=100.2, bottom=94.1,
        top_ext=ext(1, 100.2, HIGH), bottom_ext=ext(2, 94.1, LOW),
        touches_top=5, touches_bottom=5,
    )

    assert len(dedupe([zone, twin])) == 1


def test_dedupe_keeps_a_different_box():
    first = ConsolidationZone(
        start=0, end=20, top=100.0, bottom=94.0,
        top_ext=ext(0, 100.0, HIGH), bottom_ext=ext(1, 94.0, LOW),
        touches_top=5, touches_bottom=5,
    )
    second = ConsolidationZone(
        start=40, end=70, top=120.0, bottom=112.0,
        top_ext=ext(40, 120.0, HIGH), bottom_ext=ext(41, 112.0, LOW),
        touches_top=5, touches_bottom=5,
    )

    assert len(dedupe([first, second])) == 2


def test_prune_keeps_consecutive_boxes():
    """MGNT 1h: 03.11-05.11 (3.1%) and 10.11-19.11 (5.3%) — both are real."""
    wide = ConsolidationZone(
        start=100, end=272, top=2049.0, bottom=1941.5,
        top_ext=ext(100, 2049.0, HIGH), bottom_ext=ext(105, 1941.5, LOW),
        touches_top=10, touches_bottom=6,
    )
    narrow = ConsolidationZone(
        start=20, end=56, top=1817.0, bottom=1760.5,
        top_ext=ext(20, 1817.0, HIGH), bottom_ext=ext(21, 1760.5, LOW),
        touches_top=6, touches_bottom=3,
    )

    assert len(prune([wide, narrow], overlap=0.8)) == 2


def test_prune_drops_a_mostly_overlapping_box():
    wide = ConsolidationZone(
        start=0, end=100, top=100.0, bottom=94.0,
        top_ext=ext(0, 100.0, HIGH), bottom_ext=ext(1, 94.0, LOW),
        touches_top=8, touches_bottom=8,
    )
    nested = ConsolidationZone(
        start=10, end=50, top=99.0, bottom=95.0,
        top_ext=ext(10, 99.0, HIGH), bottom_ext=ext(11, 95.0, LOW),
        touches_top=4, touches_bottom=4,
    )

    assert len(prune([wide, nested], overlap=0.8)) == 1


def test_prune_drops_a_near_copy():
    wide = ConsolidationZone(
        start=0, end=100, top=100.0, bottom=94.0,
        top_ext=ext(0, 100.0, HIGH), bottom_ext=ext(1, 94.0, LOW),
        touches_top=8, touches_bottom=8,
    )
    copy = ConsolidationZone(
        start=2, end=95, top=100.0, bottom=94.0,
        top_ext=ext(2, 100.0, HIGH), bottom_ext=ext(3, 94.0, LOW),
        touches_top=8, touches_bottom=8,
    )

    assert len(prune([wide, copy], overlap=0.8)) == 1


def test_select_zones_runs_the_whole_chain():
    candles = box_bars(30)
    candles[29] = bar(29, 96.0, 105.0)

    zones = select_zones(candles, [ext(0, 100.0, HIGH), ext(1, 94.0, LOW)], break_pct=0.1)

    assert len(zones) == 1


def test_summarize_counts_alive_and_broken():
    alive = ConsolidationZone(
        start=0, end=10, top=100.0, bottom=94.0,
        top_ext=ext(0, 100.0, HIGH), bottom_ext=ext(1, 94.0, LOW),
        touches_top=4, touches_bottom=4,
    )
    broken = ConsolidationZone(
        start=20, end=30, top=110.0, bottom=104.0,
        top_ext=ext(20, 110.0, HIGH), bottom_ext=ext(21, 104.0, LOW),
        touches_top=4, touches_bottom=4, broken=UP,
    )

    assert summarize([alive, broken]) == {"zones": 2, "zones_alive": 1, "zones_broken": 1}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"break_pct": -1.0},
        {"max_width_pct": 0.0},
        {"min_bars": 0},
        {"min_touches": 0},
        {"balance": 0.0},
        {"balance": 1.5},
        {"touch_pct": -0.1},
    ],
)
def test_bad_parameters_are_rejected(kwargs):
    with pytest.raises(ValueError):
        find_zones([], [], **kwargs)


def test_bad_overlap_is_rejected():
    with pytest.raises(ValueError):
        prune([], overlap=0.0)
