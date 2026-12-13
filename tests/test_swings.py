"""Body-based swings: pivot rule, body over wicks, zig-zag thinning (ADR-041).

Synthetic candles only: no database, no network, no clock.
"""

from datetime import datetime, timedelta, timezone

import pytest

from src.market_data.models import Candle
from src.visualization.candles_chart import ChartSeries, build_multi_figure, swing_markers
from src.visualization.swings import (
    Swing,
    body_high,
    body_low,
    filter_swings,
    find_swings,
    pivot_candidates,
)

MSK = timezone(timedelta(hours=3))
START = datetime(2026, 1, 5, 10, 0, tzinfo=MSK)


def candle(
    open_: float,
    close: float,
    *,
    high: float | None = None,
    low: float | None = None,
    index: int = 0,
) -> Candle:
    """One candle; wicks default to the body edges."""
    return Candle(
        open_time=START + timedelta(hours=index),
        open=open_,
        high=max(open_, close) if high is None else high,
        low=min(open_, close) if low is None else low,
        close=close,
        volume=100,
        is_complete=True,
        candle_source=1,
    )


def body_series(closes: list[float]) -> list[Candle]:
    """Doji bars: body top == body bottom == `close`, so bodies are unambiguous.

    With `open = previous close` the body of a neighbour would share an edge
    with the pivot body and the strict comparison would reject the pivot.
    """
    return [candle(close, close, index=i) for i, close in enumerate(closes)]


def test_body_high_and_low_ignore_wicks() -> None:
    bar = candle(10.0, 12.0, high=50.0, low=1.0)
    assert body_high(bar) == 12.0
    assert body_low(bar) == 10.0


def test_wick_only_extreme_is_not_a_pivot() -> None:
    """A long upper wick above a small body must not become a swing high."""
    candles = body_series([10.0, 11.0, 12.0])
    # Middle bar: body top 11, but the wick reaches 99.
    candles[1] = candle(10.5, 11.0, high=99.0, low=10.4, index=1)
    assert pivot_candidates(candles, left=1, right=1) == []


def test_body_extreme_is_a_pivot() -> None:
    candles = body_series([10.0, 12.0, 11.0])
    found = pivot_candidates(candles, left=1, right=1)
    assert len(found) == 1
    assert found[0].kind == "high"
    assert found[0].index == 1
    assert found[0].price == 12.0
    assert found[0].time == candles[1].open_time


def test_low_pivot_is_mirrored() -> None:
    candles = body_series([12.0, 10.0, 11.0])
    found = pivot_candidates(candles, left=1, right=1)
    assert [(swing.kind, swing.index, swing.price) for swing in found] == [("low", 1, 10.0)]


def test_equal_body_is_not_a_strict_pivot() -> None:
    """Ties are not pivots: strict comparison keeps the rule deterministic."""
    candles = body_series([10.0, 12.0, 12.0, 11.0])
    found = pivot_candidates(candles, left=1, right=1)
    assert all(swing.price != 12.0 for swing in found)


def test_body_outside_bar_is_skipped() -> None:
    """Both a body high and a body low: the direction is ambiguous."""
    candles = [
        candle(10.0, 10.0, index=0),
        candle(9.0, 13.0, index=1),  # body 9..13, wider than both neighbours
        candle(11.0, 11.0, index=2),
    ]
    assert pivot_candidates(candles, left=1, right=1) == []


def test_short_series_has_no_pivots() -> None:
    candles = body_series([10.0, 11.0, 10.0])
    assert pivot_candidates(candles, left=3, right=3) == []
    assert find_swings(candles, left=3, right=3) == []


@pytest.mark.parametrize(("left", "right"), [(0, 3), (3, 0), (-1, 3)])
def test_non_positive_window_is_rejected(left: int, right: int) -> None:
    with pytest.raises(ValueError):
        pivot_candidates(body_series([10.0, 11.0, 10.0]), left=left, right=right)


def test_negative_threshold_is_rejected() -> None:
    with pytest.raises(ValueError):
        filter_swings([], min_move_pct=-0.1)


def test_small_move_is_filtered_out() -> None:
    """0.5% turn with a 1% threshold disappears; 2% turn stays."""
    tiny = [
        Swing(0, START, 10.0, "low"),
        Swing(2, START + timedelta(hours=2), 10.05, "high"),
    ]
    assert len(filter_swings(tiny, min_move_pct=1.0)) == 1

    big = [
        Swing(0, START, 10.0, "low"),
        Swing(2, START + timedelta(hours=2), 10.5, "high"),
    ]
    kept = filter_swings(big, min_move_pct=1.0)
    assert [swing.kind for swing in kept] == ["low", "high"]


def test_zero_threshold_keeps_every_turn() -> None:
    candidates = [
        Swing(0, START, 10.0, "low"),
        Swing(1, START + timedelta(hours=1), 10.001, "high"),
        Swing(2, START + timedelta(hours=2), 9.999, "low"),
    ]
    assert len(filter_swings(candidates, min_move_pct=0.0)) == 3


def test_same_kind_keeps_the_more_extreme_swing() -> None:
    candidates = [
        Swing(0, START, 10.0, "low"),
        Swing(1, START + timedelta(hours=1), 11.0, "high"),
        Swing(2, START + timedelta(hours=2), 12.0, "high"),
        Swing(3, START + timedelta(hours=3), 11.5, "high"),
    ]
    kept = filter_swings(candidates, min_move_pct=1.0)
    assert [(swing.kind, swing.price) for swing in kept] == [("low", 10.0), ("high", 12.0)]


def test_lower_low_replaces_previous_low() -> None:
    candidates = [
        Swing(0, START, 12.0, "high"),
        Swing(1, START + timedelta(hours=1), 10.0, "low"),
        Swing(2, START + timedelta(hours=2), 9.0, "low"),
    ]
    kept = filter_swings(candidates, min_move_pct=1.0)
    assert [(swing.kind, swing.price) for swing in kept] == [("high", 12.0), ("low", 9.0)]


def test_last_swing_is_provisional() -> None:
    candidates = [
        Swing(0, START, 10.0, "low"),
        Swing(1, START + timedelta(hours=1), 12.0, "high"),
    ]
    kept = filter_swings(candidates, min_move_pct=1.0)
    assert [swing.provisional for swing in kept] == [False, True]


def test_single_swing_is_provisional() -> None:
    kept = filter_swings([Swing(0, START, 10.0, "low")], min_move_pct=1.0)
    assert len(kept) == 1
    assert kept[0].provisional is True


def test_swings_alternate_in_kind() -> None:
    """After thinning, no two neighbouring swings share a kind."""
    closes = [10, 11, 10.1, 11.5, 10.4, 12.2, 10.9, 11.1, 13.0, 11.8]
    swings = find_swings(body_series(closes), left=1, right=1, min_move_pct=0.5)
    kinds = [swing.kind for swing in swings]
    assert all(a != b for a, b in zip(kinds, kinds[1:], strict=False))


def test_find_swings_is_deterministic() -> None:
    closes = [10.0, 11.0, 10.0, 12.0, 11.0, 9.0, 10.0, 13.0, 12.0, 11.0]
    candles = body_series(closes)
    first = find_swings(candles, left=1, right=1, min_move_pct=1.0)
    second = find_swings(candles, left=1, right=1, min_move_pct=1.0)
    assert first == second


def test_marker_layers_split_highs_lows_and_provisional() -> None:
    swings = [
        Swing(0, START, 10.0, "low"),
        Swing(1, START + timedelta(hours=1), 12.0, "high", provisional=True),
    ]
    layers = swing_markers(swings)
    names = [layer.name for layer in layers]
    assert names == ["swing high provisional", "swing low"]
    high_layer = layers[0]
    assert high_layer.symbol == "circle-open"
    assert high_layer.ys == [12.0]
    low_layer = layers[1]
    assert low_layer.symbol == "circle"
    assert low_layer.ys == [10.0]


def test_marker_layers_are_empty_without_swings() -> None:
    assert swing_markers([]) == []


def test_multi_figure_switches_timeframes_and_their_price_grid() -> None:
    one_hour = body_series([10.0, 12.0, 11.0])
    daily = body_series([10.0, 20.0, 15.0])
    series = [
        ChartSeries(timeframe="1h", candles=one_hour, note="swings 3:3 0.5%"),
        ChartSeries(timeframe="1d", candles=daily, note="swings 3:3 2%"),
    ]

    fig = build_multi_figure(series, ticker="T", price_grid_step=5.0)

    menu = fig.layout.updatemenus[0]
    assert [button.label for button in menu.buttons] == ["1h", "1d"]
    assert menu.active == 0
    # Only the first series is visible on load.
    visible = [trace.visible for trace in fig.data]
    assert visible[0] is True
    assert any(value is False for value in visible)
    # Each button carries the shapes of its own timeframe.
    for button in menu.buttons:
        shapes = button.args[1]["shapes"]
        assert shapes
        assert all(shape["xref"] == "paper" for shape in shapes)


def test_multi_figure_without_grid_has_no_shapes() -> None:
    series = [ChartSeries(timeframe="1h", candles=body_series([10.0, 12.0, 11.0]))]

    fig = build_multi_figure(series, ticker="T", price_grid=False)

    assert not fig.layout.shapes
    assert fig.layout.updatemenus[0].buttons[0].args[1]["shapes"] == []


def test_multi_figure_requires_a_series() -> None:
    with pytest.raises(ValueError, match="at least one series"):
        build_multi_figure([], ticker="T")
