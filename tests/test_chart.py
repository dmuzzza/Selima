"""Static chart: layers, marker counts, weekend rule, ex-bars, HTML output.

Synthetic candles only: no database, no network, no clock.
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from src.market_data.models import Candle
from src.strategies.base_strategy import Signal, Trade
from src.visualization.candles_chart import (
    LineOverlay,
    build_figure,
    msk_weekday,
    price_levels,
    summary_line,
    trade_bps,
    weekend_flags,
    write_html,
)

MSK = timezone(timedelta(hours=3))
START = datetime(2026, 1, 5, 10, 0, tzinfo=MSK)  # Monday


def make_candles(closes: list[float], start: datetime = START) -> list[Candle]:
    """One-hour candles around a flat 1.0 range; volume is never zero."""
    candles = []
    for index, close in enumerate(closes):
        open_ = closes[index - 1] if index else close
        candles.append(
            Candle(
                open_time=start + timedelta(hours=index),
                open=open_,
                high=max(open_, close) + 0.5,
                low=min(open_, close) - 0.5,
                close=close,
                volume=100 + index,
                is_complete=True,
                candle_source=1,
            )
        )
    return candles


def make_trade(
    *,
    trade_id: int = 1,
    entry_time: datetime,
    exit_time: datetime | None,
    entry_price: float = 100.0,
    exit_price: float | None = 101.0,
    signal_type: str = "BULLISH",
    tp_level: float = 103.0,
    sl_level: float = 98.0,
    quantity: float = 100_000.0,
    pnl_net: float | None = 250.0,
    exit_reason: str | None = "TP",
) -> Trade:
    return Trade(
        trade_id=trade_id,
        entry_time=entry_time,
        entry_index=0,
        entry_price=entry_price,
        signal_type=signal_type,
        tp_level=tp_level,
        sl_level=sl_level,
        quantity=quantity,
        exit_time=exit_time,
        exit_price=exit_price,
        exit_reason=exit_reason,
        pnl_net=pnl_net,
    )


def trace(fig, name: str):
    for candidate in fig.data:
        if candidate.name == name:
            return candidate
    return None


# ── empty input ────────────────────────────────────────────────────────────


def test_empty_series_returns_labelled_empty_chart():
    fig = build_figure([], ticker="SBER", timeframe="4h")

    assert not fig.data
    assert fig.layout.annotations[0].text == "no candles for this window"


def test_candles_and_volume_are_drawn():
    fig = build_figure(make_candles([1.0, 2.0, 3.0]), ticker="SBER", timeframe="1h")

    assert fig.data[0].type == "candlestick"
    volume = trace(fig, "Volume")
    assert volume is not None
    assert len(volume.y) == 3


# ── signals ────────────────────────────────────────────────────────────────


def test_signals_are_split_by_direction():
    candles = make_candles([1.0, 2.0])
    signals = [
        Signal(timestamp=candles[0].open_time, candle_index=0, signal_type="BULLISH", price=1.5),
        Signal(timestamp=candles[1].open_time, candle_index=1, signal_type="BEARISH", price=2.5),
    ]

    fig = build_figure(candles, ticker="SBER", timeframe="1h", signals=signals)

    assert len(trace(fig, "signal long").x) == 1
    assert len(trace(fig, "signal short").x) == 1


def test_no_signal_traces_when_signals_are_empty():
    fig = build_figure(make_candles([1.0]), ticker="SBER", timeframe="1h")

    assert trace(fig, "signal long") is None
    assert trace(fig, "signal short") is None


# ── trades ─────────────────────────────────────────────────────────────────


def test_closed_trade_draws_entry_exit_and_holding_line():
    candles = make_candles([1.0, 2.0, 3.0])
    trade = make_trade(entry_time=candles[0].open_time, exit_time=candles[2].open_time)

    fig = build_figure(candles, ticker="SBER", timeframe="1h", trades=[trade])

    assert len(trace(fig, "entry long").x) == 1
    assert len(trace(fig, "exit").x) == 1
    holding = trace(fig, "holding")
    assert holding.x == (candles[0].open_time, candles[2].open_time, None)


def test_hover_carries_pnl_bps_and_exit_reason():
    candles = make_candles([1.0, 2.0])
    trade = make_trade(entry_time=candles[0].open_time, exit_time=candles[1].open_time)

    fig = build_figure(candles, ticker="SBER", timeframe="1h", trades=[trade])

    text = trace(fig, "exit").text[0]
    assert "net +250.00 RUB" in text
    assert "+25.00 bps" in text
    assert "exit TP" in text


def test_short_trade_goes_to_the_short_entry_layer():
    candles = make_candles([1.0, 2.0])
    trade = make_trade(
        entry_time=candles[0].open_time,
        exit_time=candles[1].open_time,
        signal_type="BEARISH",
        pnl_net=-100.0,
    )

    fig = build_figure(candles, ticker="SBER", timeframe="1h", trades=[trade])

    assert trace(fig, "entry short") is not None
    assert trace(fig, "entry long") is None


def test_open_trade_draws_entry_without_exit():
    candles = make_candles([1.0, 2.0])
    trade = make_trade(
        entry_time=candles[0].open_time,
        exit_time=None,
        exit_price=None,
        pnl_net=None,
        exit_reason=None,
    )

    fig = build_figure(candles, ticker="SBER", timeframe="1h", trades=[trade])

    assert trace(fig, "entry long") is not None
    assert trace(fig, "exit") is None
    assert trace(fig, "holding") is None


def test_percent_levels_are_drawn_as_tp_and_sl_layers():
    candles = make_candles([1.0, 2.0])
    trade = make_trade(entry_time=candles[0].open_time, exit_time=candles[1].open_time)

    fig = build_figure(candles, ticker="SBER", timeframe="1h", trades=[trade])

    assert trace(fig, "TP").y == (103.0, 103.0, None)
    assert trace(fig, "SL").y == (98.0, 98.0, None)


def test_by_rule_infinite_levels_produce_no_tp_sl_layers():
    """`ByRuleExitPolicy.levels()` returns +/-inf: no lines must stretch the axis."""
    candles = make_candles([1.0, 2.0])
    trade = make_trade(
        entry_time=candles[0].open_time,
        exit_time=candles[1].open_time,
        tp_level=float("inf"),
        sl_level=float("-inf"),
        exit_reason="TIME",
    )

    fig = build_figure(candles, ticker="SBER", timeframe="1h", trades=[trade])

    assert trace(fig, "TP") is None
    assert trace(fig, "SL") is None


# ── weekend bars ───────────────────────────────────────────────────────────


def test_weekend_flags_follow_the_msk_weekday():
    saturday = datetime(2026, 1, 10, 12, 0, tzinfo=MSK)
    monday = datetime(2026, 1, 12, 12, 0, tzinfo=MSK)
    candles = make_candles([1.0, 2.0], start=saturday)

    assert weekend_flags(candles) == [True, True]
    assert weekend_flags(make_candles([1.0], start=monday)) == [False]


def test_msk_weekday_converts_aware_utc_values():
    """Friday 22:00 UTC is Saturday 01:00 MSK: a weekend bar by the session rule."""
    friday_late_utc = datetime(2026, 1, 9, 22, 0, tzinfo=UTC)

    assert msk_weekday(friday_late_utc) == 5


def test_weekend_markers_can_be_switched_off():
    candles = make_candles([1.0, 2.0], start=datetime(2026, 1, 10, 12, 0, tzinfo=MSK))

    marked = build_figure(candles, ticker="SBER", timeframe="1h", weekend_style="markers")
    plain = build_figure(candles, ticker="SBER", timeframe="1h", weekend_style="none")

    assert len(trace(marked, "weekend bar").x) == 2
    assert trace(plain, "weekend bar") is None


def test_weekend_style_black_repaints_only_the_weekend_bars():
    candles = make_candles(
        [1.0, 2.0, 3.0], start=datetime(2026, 1, 10, 12, 0, tzinfo=MSK)
    )  # Saturday, Saturday, Sunday
    fig = build_figure(candles, ticker="SBER", timeframe="1h", weekend_style="black")

    weekend = trace(fig, "weekend bar")
    assert weekend.type == "candlestick"
    assert len(weekend.x) == 3
    assert weekend.increasing.fillcolor == "#111111"
    assert weekend.showlegend is False
    # No open squares left: the old marker layer is gone.
    weekend_traces = [candidate for candidate in fig.data if candidate.name == "weekend bar"]
    assert all(candidate.type == "candlestick" for candidate in weekend_traces)


def test_weekend_style_black_skips_weekdays():
    candles = make_candles([1.0, 2.0])  # Monday, Monday
    fig = build_figure(candles, ticker="SBER", timeframe="1h", weekend_style="black")

    assert trace(fig, "weekend bar") is None


def test_unknown_weekend_style_is_rejected():
    with pytest.raises(ValueError, match="weekend_style must be one of"):
        build_figure(make_candles([1.0]), ticker="SBER", timeframe="1h", weekend_style="grey")


# ── price grid ─────────────────────────────────────────────────────────────


def test_price_levels_auto_step_keeps_the_grid_readable():
    """46 rubles of span: step 5 keeps 9 lines, step 10 only 5 — the finer wins."""
    levels = price_levels(47.0, 93.0)
    assert levels == [50.0, 55.0, 60.0, 65.0, 70.0, 75.0, 80.0, 85.0, 90.0]


def test_price_levels_auto_step_coarsens_on_a_wide_range():
    """A 3000-ruble span must not produce 3000 unit lines."""
    levels = price_levels(2000.0, 5000.0)
    assert len(levels) <= 15
    assert levels[0] == 2000.0
    assert all(float(level).is_integer() for level in levels)


def test_price_levels_explicit_step_gives_whole_rubles():
    levels = price_levels(50.0, 53.0, step=1.0)
    assert levels == [50.0, 51.0, 52.0, 53.0]


def test_price_levels_are_bounded_by_the_range():
    levels = price_levels(10.5, 20.5, step=5.0)
    assert levels == [15.0, 20.0]


def test_price_levels_empty_for_flat_or_inverted_range():
    assert price_levels(10.0, 10.0) == []
    assert price_levels(11.0, 10.0) == []


def test_price_levels_reject_bad_arguments():
    with pytest.raises(ValueError):
        price_levels(10.0, 20.0, step=0)
    with pytest.raises(ValueError):
        price_levels(10.0, 20.0, max_lines=0)


def test_price_grid_is_drawn_as_full_width_shapes():
    candles = make_candles([50.0, 60.0])
    fig = build_figure(
        candles, ticker="SBER", timeframe="1h", price_grid=True, price_grid_step=5.0
    )

    shapes = fig.layout.shapes
    assert shapes
    assert all(shape.xref == "paper" for shape in shapes)
    assert all(shape.layer == "below" for shape in shapes)
    ys = sorted(shape.y0 for shape in shapes)
    assert ys[0] >= 49.0 and ys[-1] <= 61.0


def test_price_grid_is_off_by_default():
    fig = build_figure(make_candles([50.0, 60.0]), ticker="SBER", timeframe="1h")
    assert not fig.layout.shapes


# ── dividend ex-bars ───────────────────────────────────────────────────────


def test_ex_bar_marker_sits_on_the_bar_high():
    candles = make_candles([1.0, 2.0])

    fig = build_figure(
        candles, ticker="SBER", timeframe="1h", ex_bars=[candles[1].open_time]
    )

    marker = trace(fig, "ex-dividend")
    assert marker.x == (candles[1].open_time,)
    assert marker.y == (candles[1].high,)


def test_ex_bar_outside_the_series_is_ignored():
    candles = make_candles([1.0, 2.0])

    fig = build_figure(
        candles,
        ticker="SBER",
        timeframe="1h",
        ex_bars=[datetime(2020, 1, 1, 10, 0, tzinfo=MSK)],
    )

    assert trace(fig, "ex-dividend") is None


# ── indicator overlays ─────────────────────────────────────────────────────


def test_overlay_line_is_drawn_with_its_own_style():
    candles = make_candles([1.0, 2.0, 3.0])
    overlay = LineOverlay(
        name="SMA2",
        values=[None, 1.5, 2.5],
        color="#123456",
        width=2.0,
        dash="dash",
    )

    fig = build_figure(
        candles, ticker="SBER", timeframe="1h", overlays=[overlay]
    )

    line = trace(fig, "SMA2")
    assert line.y == (None, 1.5, 2.5)
    assert line.line.color == "#123456"
    assert line.line.dash == "dash"


def test_overlay_length_must_match_the_series():
    candles = make_candles([1.0, 2.0])
    overlay = LineOverlay(name="bad", values=[1.0], color="#000000")

    with pytest.raises(ValueError, match="1 values for 2 bars"):
        build_figure(candles, ticker="SBER", timeframe="1h", overlays=[overlay])


# ── statistics ─────────────────────────────────────────────────────────────


def test_trade_bps_uses_the_position_notional():
    trade = make_trade(
        entry_time=START, exit_time=START, quantity=200_000.0, pnl_net=500.0
    )

    assert trade_bps(trade) == pytest.approx(25.0)


def test_trade_bps_is_none_without_pnl_or_quantity():
    no_pnl = make_trade(entry_time=START, exit_time=START, pnl_net=None)
    no_size = make_trade(entry_time=START, exit_time=START, quantity=0.0)

    assert trade_bps(no_pnl) is None
    assert trade_bps(no_size) is None


def test_summary_line_reports_bars_and_trades():
    trade = make_trade(entry_time=START, exit_time=START, quantity=100_000.0, pnl_net=250.0)

    line = summary_line([trade], ticker="SBER", timeframe="4h", bars=500)

    assert line == "SBER 4h · 500 bars · 1 trades · net +250.00 RUB · +25.00 bps · win 100.0%"


def test_summary_line_without_closed_trades():
    assert (
        summary_line([], ticker="SBER", timeframe="4h", bars=10)
        == "SBER 4h · 10 bars · no closed trades"
    )


# ── HTML output ────────────────────────────────────────────────────────────


def test_write_html_creates_a_file_with_drawing_tools(tmp_path):
    fig = build_figure(make_candles([1.0, 2.0]), ticker="SBER", timeframe="4h")
    target = tmp_path / "nested" / "sber.html"

    written = write_html(fig, target)

    assert written == target
    html = target.read_text(encoding="utf-8")
    assert "drawline" in html
    assert "eraseshape" in html
    assert "SBER" in html
