"""Doji among the body extrema: the body/range rule and major priority."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.market_data.models import Candle
from src.visualization.doji import find_doji, summarize
from src.visualization.situation import HIGH, LOW, MINOR, BodyExtremum

START = datetime(2026, 11, 1, 9, 0)


def bar(index: int, open_: float, close: float, high: float, low: float) -> Candle:
    return Candle(
        open_time=START + timedelta(hours=index),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1,
    )


def ext(index: int, price: float, kind: str = HIGH, scale: str = "major") -> BodyExtremum:
    return BodyExtremum(
        index=index,
        time=START + timedelta(hours=index),
        price=price,
        kind=kind,
        scale=scale,
    )


def test_a_narrow_body_is_a_doji():
    candles = [bar(0, 100.0, 100.2, 104.0, 96.0)]

    found = find_doji(candles, [ext(0, 100.2)])

    assert len(found) == 1
    assert found[0].index == 0
    assert found[0].body == pytest.approx(0.2)
    assert found[0].range == pytest.approx(8.0)
    assert found[0].body_ratio == pytest.approx(0.025)


def test_a_wide_body_is_not_a_doji():
    candles = [bar(0, 96.0, 104.0, 104.0, 96.0)]

    assert find_doji(candles, [ext(0, 104.0)]) == []


def test_the_threshold_is_the_body_share_of_the_range():
    candles = [bar(0, 100.0, 101.0, 104.0, 96.0)]  # body 1.0 of range 8.0 = 12.5%

    assert find_doji(candles, [ext(0, 101.0)], max_body_ratio=0.12) == []
    assert len(find_doji(candles, [ext(0, 101.0)], max_body_ratio=0.13)) == 1


def test_shadows_do_not_matter():
    """A long-legged doji and a short one both qualify."""
    candles = [
        bar(0, 100.0, 100.05, 110.0, 90.0),
        bar(1, 100.0, 100.05, 100.6, 99.4),
    ]

    found = find_doji(candles, [ext(0, 100.05), ext(1, 100.05)])

    assert [item.index for item in found] == [0, 1]


def test_a_flat_bar_without_range_is_skipped():
    candles = [bar(0, 100.0, 100.0, 100.0, 100.0)]

    assert find_doji(candles, [ext(0, 100.0)]) == []


def test_only_bars_that_are_extrema_are_checked():
    candles = [
        bar(0, 100.0, 100.1, 104.0, 96.0),  # doji, not an extremum
        bar(1, 96.0, 104.0, 104.0, 96.0),
    ]

    assert find_doji(candles, [ext(1, 104.0)]) == []


def test_a_major_entry_wins_over_a_minor_one():
    candles = [bar(0, 100.0, 100.1, 104.0, 96.0)]

    found = find_doji(candles, [ext(0, 100.1, HIGH, MINOR), ext(0, 100.1, HIGH, "major")])

    assert len(found) == 1
    assert found[0].scale == "major"


def test_a_minor_entry_does_not_replace_a_major_one():
    candles = [bar(0, 100.0, 100.1, 104.0, 96.0)]

    found = find_doji(candles, [ext(0, 100.1, HIGH, "major"), ext(0, 100.1, HIGH, MINOR)])

    assert len(found) == 1
    assert found[0].scale == "major"


def test_results_are_sorted_by_index():
    candles = [bar(index, 100.0, 100.1, 104.0, 96.0) for index in range(6)]

    found = find_doji(candles, [ext(5, 100.1), ext(0, 100.1)])

    assert [item.index for item in found] == [0, 5]


def test_kind_is_kept_from_the_extremum():
    candles = [bar(0, 100.0, 100.1, 104.0, 96.0)]

    found = find_doji(candles, [ext(0, 96.0, LOW)])

    assert found[0].kind == LOW
    assert found[0].is_high is False


def test_zero_ratio_keeps_only_a_perfect_doji():
    """A zero body is a doji at any threshold; `--doji-ratio 0` disables it in the CLI."""
    candles = [
        bar(0, 100.0, 100.0, 104.0, 96.0),
        bar(1, 100.0, 100.1, 104.0, 96.0),
    ]

    found = find_doji(candles, [ext(0, 100.0), ext(1, 100.1)], max_body_ratio=0.0)

    assert [item.index for item in found] == [0]


@pytest.mark.parametrize("ratio", [-0.1, 1.5])
def test_bad_ratio_is_rejected(ratio):
    with pytest.raises(ValueError):
        find_doji([], [], max_body_ratio=ratio)


def test_summarize_counts_highs_and_lows():
    candles = [
        bar(0, 100.0, 100.1, 104.0, 96.0),
        bar(1, 100.0, 100.1, 104.0, 96.0),
    ]
    found = find_doji(candles, [ext(0, 104.0, HIGH), ext(1, 96.0, LOW)])

    assert summarize(found) == {"doji": 2, "doji_high": 1, "doji_low": 1}
