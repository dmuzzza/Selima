"""Trends Levels workspace: causal extrema, config, strategy contract and page."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.backtest.causality import audit_causality, execution_violations, live_parity_violations
from src.backtest.level_breakout import LevelRules, build_causal_structure
from src.market_data.models import Candle
from src.strategies.strategy_registry import get_available_strategies, get_strategy_class
from src.strategies.trends_levels import TrendsLevelsStrategy
from src.strategies.trends_levels.analysis import analyze_series, build_report_payload
from src.strategies.trends_levels.config import (
    TrendsLevelsConfigError,
    get_config,
    get_default_config,
)
from src.strategies.trends_levels.extrema import (
    CausalExtremum,
    find_causal_extrema,
    without_weekend,
)
from src.strategies.trends_levels.indicators import (
    ema_series,
    macd_series,
    rsi_series,
    volume_ratio,
)
from src.strategies.trends_levels.lines import (
    build_trend_lines,
    line_angle_deg,
    merge_extensions,
)
from src.strategies.trends_levels.page import (
    PLACEHOLDER,
    TEMPLATE_PATH,
    build,
    build_slice,
    load_payload,
    main,
)
from src.strategies.trends_levels.report import (
    PLACEHOLDER as REPORT_PLACEHOLDER,
)
from src.strategies.trends_levels.report import (
    TEMPLATE_PATH as REPORT_TEMPLATE_PATH,
)
from src.strategies.trends_levels.report import (
    main as report_main,
)
from src.strategies.trends_levels.signals import scan_signals

START = datetime(2026, 1, 5, 10)  # Monday
PAYLOAD = {"order": {"tickers": ["SBER"]}, "meta": {"visible": 300}, "tickers": {}}


def flat_candles(prices: Sequence[float]) -> list[Candle]:
    """Hourly candles with the body at `price` and a minimal range around it."""
    return [
        Candle(
            open_time=START + timedelta(hours=i),
            open=price,
            high=price * 1.0005,
            low=price * 0.9995,
            close=price,
            volume=1000,
        )
        for i, price in enumerate(prices)
    ]


def wave_candles(count: int) -> list[Candle]:
    """4h weekday candles of a smooth wave: plenty of body extrema on both sides."""
    candles: list[Candle] = []
    previous = 100.0
    moment = START
    while len(candles) < count:
        if moment.weekday() < 5:
            close = 100.0 + 5.0 * math.sin(len(candles) / 6.0)
            open_ = previous
            candles.append(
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
    return candles


# ── causal extrema ────────────────────────────────────────────────────────────


def test_an_extremum_is_confirmed_only_after_the_window() -> None:
    """The peak at bar 3 is known at bar 3 + window (6), not earlier."""
    prices = [100, 101, 104, 105, 105, 103, 101, 100, 99, 100]
    found = find_causal_extrema(flat_candles(prices), window=2, min_move_pct=1.0)

    peak = next(item for item in found if item.index == 3)
    assert peak.price == pytest.approx(105.0)
    assert peak.is_high
    assert peak.confirmed_index == 6
    assert not peak.known_at(5)
    assert peak.known_at(6)


def test_an_extremum_whose_confirmation_lies_beyond_the_series_is_dropped() -> None:
    prices = [100, 101, 104, 105, 105, 103, 101, 100, 99, 100]
    bars = flat_candles(prices)

    assert find_causal_extrema(bars[:6], window=2, min_move_pct=1.0) == []
    found = find_causal_extrema(bars[:7], window=2, min_move_pct=1.0)
    assert any(item.index == 3 and item.confirmed_index == 6 for item in found)


def test_the_extrema_of_a_prefix_match_the_extrema_of_the_whole_series() -> None:
    """Prefix invariance: cutting the series cannot change a confirmed extremum."""
    bars = flat_candles([100, 101, 104, 105, 105, 103, 101, 100, 99, 100, 102, 104, 103])
    full = find_causal_extrema(bars, window=2, min_move_pct=1.0)

    for length in range(2 * 2 + 1, len(bars) + 1):
        part = find_causal_extrema(bars[:length], window=2, min_move_pct=1.0)
        expected = [item for item in full if item.confirmed_index < length]
        assert part == expected, f"prefix[:{length}]"


def test_an_anomalous_bar_neither_becomes_an_extremum_nor_its_neighbour() -> None:
    """A weekend bar is skipped: indexes still point at the original bars."""
    saturday = datetime(2026, 1, 3, 10)  # Saturday
    bars = flat_candles([100, 101, 104, 105, 105, 103, 101, 100, 99, 100])
    # An anomalous spike on a Saturday: it must not become an extremum.
    bars.insert(
        1,
        Candle(
            open_time=saturday,
            open=200.0,
            high=200.0 * 1.0005,
            low=200.0 * 0.9995,
            close=200.0,
            volume=0,
        ),
    )

    found = find_causal_extrema(bars, window=2, min_move_pct=1.0)

    assert all(item.index != 1 for item in found)
    peak = next(item for item in found if item.price == pytest.approx(105.0))
    assert peak.index == 4  # shifted by the inserted weekend bar
    assert peak.confirmed_index == 7


def drifting_wave_candles(count: int) -> list[Candle]:
    """A flat-body wave on a 0.05 %/bar rise: low lines are 45 deg and unbroken."""
    candles: list[Candle] = []
    moment = START
    i = 0
    while len(candles) < count:
        if moment.weekday() < 5:
            price = 100.0 + 0.05 * i + 5.0 * math.sin(i / 6.0)
            candles.append(
                Candle(
                    open_time=moment,
                    open=price,
                    high=price * 1.001,
                    low=price * 0.999,
                    close=price,
                    volume=1000,
                )
            )
            i += 1
        moment += timedelta(hours=4)
    return candles


def test_a_short_series_gives_no_extrema() -> None:
    assert find_causal_extrema(flat_candles([100, 101, 100]), window=2, min_move_pct=1.0) == []


def test_weekend_bars_are_dropped_from_the_series() -> None:
    """Weekend sessions are noise: removed from the series, indexes remapped."""
    bars = flat_candles([100, 101, 104, 105, 105, 103, 101, 100, 99, 100])
    saturday = Candle(
        open_time=datetime(2026, 1, 3, 10),  # Saturday
        open=200.0,
        high=200.5,
        low=199.5,
        close=200.0,
        volume=0,
    )
    bars.insert(1, saturday)

    kept, index_map = without_weekend(bars)

    assert len(kept) == 10
    assert saturday not in kept
    assert index_map == [0, 2, 3, 4, 5, 6, 7, 8, 9, 10]


def test_the_slice_has_no_weekend_bars() -> None:
    candles = wave_candles(120)
    saturday = datetime(2026, 1, 10, 12)  # Saturday
    noisy = list(candles)
    noisy.insert(
        10,
        Candle(
            open_time=saturday,
            open=200.0,
            high=200.5,
            low=199.5,
            close=200.0,
            volume=1000,
        ),
    )

    data = build_slice(noisy, timeframe="4h")

    assert len(data["bars"]) == 120
    assert all(
        datetime.fromtimestamp(bar[0] / 1000).weekday() < 5 for bar in data["bars"]
    )
    assert data["summary"]["weekend"] == 1
    assert data["summary"]["bars"] == 120


# ── config ────────────────────────────────────────────────────────────────────


def test_the_config_is_one_source_per_timeframe() -> None:
    config = get_default_config("4h")

    assert config["window"] == 15
    assert config["min_move_pct"] == pytest.approx(1.5)
    assert config["minor_window"] == 5
    assert config["minor_min_move_pct"] == pytest.approx(0.6)
    assert get_default_config("1h")["min_move_pct"] == pytest.approx(0.8)
    assert get_default_config("1d")["min_move_pct"] == pytest.approx(2.5)


def test_an_unknown_timeframe_raises() -> None:
    with pytest.raises(TrendsLevelsConfigError, match="no extrema thresholds"):
        get_default_config("7m")


# ── strategy contract ─────────────────────────────────────────────────────────


def test_the_strategy_is_registered() -> None:
    assert get_available_strategies()["trends_levels"] == "Trends Levels"
    assert get_strategy_class("trends_levels") is TrendsLevelsStrategy


def test_the_live_methods_are_inherited() -> None:
    """Backtest and live share the engine: the strategy writes only detect_signals."""
    for name in ("execute_trades", "check_last_signal", "execute_live_trades"):
        assert name not in TrendsLevelsStrategy.__dict__


def test_the_strategy_is_causal_on_both_paths() -> None:
    """The audit runs on a synthetic series and must stay clean."""
    strategy = TrendsLevelsStrategy("4h")
    candles = wave_candles(120)

    report = audit_causality(strategy, candles)
    assert report.clean
    assert live_parity_violations(strategy, candles) == []
    assert strategy.min_candles == 2 * strategy.window + 2


# ── page ──────────────────────────────────────────────────────────────────────


def test_the_template_keeps_only_the_extrema_and_the_level_geometry() -> None:
    page = TEMPLATE_PATH.read_text(encoding="utf-8")

    assert PLACEHOLDER in page
    assert "const DATA = " + PLACEHOLDER + ";" in page
    assert "if (!DATA) {" in page
    assert "python -m src.strategies.trends_levels.page" in page
    # The level geometry is back (ADR-066): bands and the drawing read the payload.
    assert "function bandsOf(" in page
    assert "for (const lv of bandsOf(s))" in page
    # The trade model, the costs, the report and the sidebar are still gone.
    for gone in ("breakoutTrades", "tradesFor", "TP_BY_TF", "COSTS_BY_TICKER",
                 "report-table", "side-tabs", "level_split_tp"):
        assert gone not in page, gone


def test_the_slice_holds_bars_extrema_lines_extensions_and_levels() -> None:
    candles = wave_candles(120)
    data = build_slice(candles, timeframe="4h")

    assert set(data) == {
        "bars",
        "extrema",
        "minor",
        "lines",
        "extensions",
        "levels",
        "zones",
        "summary",
    }
    assert len(data["bars"]) == 120
    summary = data["summary"]
    assert summary["bars"] == 120
    assert summary["extrema"] == len(data["extrema"])
    assert summary["highs"] + summary["lows"] == summary["extrema"]
    assert summary["window"] == 15
    assert summary["min_move_pct"] == pytest.approx(1.5)
    for item in data["extrema"]:
        assert set(item) == {"i", "t", "p", "kind", "confirm"}
        assert item["confirm"] > item["i"]


# ── horizontal levels (ADR-066) ───────────────────────────────────────────────


def test_the_slice_builds_causal_levels_and_zones() -> None:
    data = build_slice(drifting_wave_candles(160), timeframe="4h")
    summary = data["summary"]

    assert data["levels"], "the wave must produce horizontal levels"
    assert summary["levels"] == len(data["levels"])
    assert summary["levels_alive"] + summary["levels_broken"] == summary["levels"]
    assert summary["zones"] == len(data["zones"])
    assert summary["level_break_pct"] == pytest.approx(0.3)
    for level in data["levels"]:
        assert set(level) >= {"i", "p", "kind", "breakI", "pts", "zone"}
        assert level["kind"] in ("high", "low")
        if level["breakI"] is not None:
            assert level["breakI"] > level["i"]
    for zone in data["zones"]:
        assert zone["lo"] <= zone["hi"]
        assert zone["kind"] in ("high", "low")


def test_the_levels_of_a_prefix_are_the_levels_of_the_whole_series() -> None:
    """The level builder is causal: a prefix cannot change a level already built."""
    candles = drifting_wave_candles(200)
    config = get_default_config("4h")
    rules = LevelRules(
        window=int(config["window"]),
        min_move_pct=float(config["min_move_pct"]),
        break_pct=float(config["level_break_pct"]),
        merge_tolerance_pct=float(config["level_merge_tolerance_pct"]),
        max_span_bars=int(config["level_max_span_bars"]),
    )
    full_levels, full_zones = build_causal_structure(candles, rules)
    assert full_levels

    for length in (80, 120, 160):
        part_levels, part_zones = build_causal_structure(candles[:length], rules)
        expected_levels = [
            (level.start_index, level.members, level.confirmed_index)
            for level in full_levels
            if level.confirmed_index < length
        ]
        assert [
            (level.start_index, level.members, level.confirmed_index)
            for level in part_levels
        ] == expected_levels, f"prefix[:{length}]"
        # A zone is known from its confirmation bar as well.
        assert all(zone.confirmed_index < length for zone in part_zones)


# ── trend lines ───────────────────────────────────────────────────────────────


def extremum(index: int, price: float, kind: str = "high", confirm: int | None = None) -> CausalExtremum:
    return CausalExtremum(
        index=index,
        confirmed_index=index + 2 if confirm is None else confirm,
        time=START + timedelta(hours=index),
        price=price,
        kind=kind,
    )


def colored_candle(moment: datetime, open_: float, close: float) -> Candle:
    """A candle with a real body: green when close > open, red otherwise."""
    return Candle(
        open_time=moment,
        open=open_,
        high=max(open_, close),
        low=min(open_, close),
        close=close,
        volume=1000,
    )


def test_a_line_joins_only_same_kind_points() -> None:
    # Highs go down 100 -> 99.5, lows go up 99 -> 99.5, 0.05 %/bar each (45 deg).
    extrema = [
        extremum(0, 100.0, "high"),
        extremum(10, 99.5, "high"),
        extremum(20, 99.0, "low"),
        extremum(30, 99.5, "low"),
    ]
    candles = flat_candles([99.0] * 10 + [100.0] * 10 + [99.6] * 10 + [100.0] * 10)

    lines = build_trend_lines(extrema, candles, scale_pct_per_bar=0.05)

    kinds = {(line.first.kind, line.second.kind) for line in lines}
    assert kinds == {("high", "high"), ("low", "low")}
    assert len(lines) == 2


def test_the_angle_comes_from_the_data_not_from_the_screen() -> None:
    """0.05 %/bar of slope is 45 degrees: the same pair gives the same angle."""
    first = extremum(0, 100.0, "high")
    second = extremum(10, 100.5, "high")  # 0.5% over 10 bars = 0.05 %/bar

    angle, slope = line_angle_deg(first, second, scale_pct_per_bar=0.05)

    assert slope == pytest.approx(0.05)
    assert angle == pytest.approx(45.0)


def test_a_flat_or_vertical_pair_is_dropped() -> None:
    candles = flat_candles([99.0] * 12)
    flat = [extremum(0, 100.0, "high"), extremum(10, 100.0, "high")]
    steep = [extremum(0, 100.0, "low"), extremum(1, 110.0, "low")]
    in_range = [extremum(0, 100.0, "high"), extremum(10, 99.5, "high")]

    assert build_trend_lines(flat, candles, scale_pct_per_bar=0.05) == []
    assert build_trend_lines(steep, candles, scale_pct_per_bar=0.05) == []
    assert len(build_trend_lines(in_range, candles, scale_pct_per_bar=0.05)) == 1


def test_the_line_goes_only_with_its_direction() -> None:
    """Highs (red) go down, lows (green) go up: the opposite pair is dropped."""
    candles = flat_candles([99.0] * 12)
    highs_up = [extremum(0, 99.5, "high"), extremum(10, 100.0, "high")]
    lows_down = [extremum(0, 100.0, "low"), extremum(10, 99.5, "low")]

    assert build_trend_lines(highs_up, candles, scale_pct_per_bar=0.05) == []
    assert build_trend_lines(lows_down, candles, scale_pct_per_bar=0.05) == []


def test_an_interior_break_drops_the_high_line() -> None:
    """A high line is broken by a green candle closing above it; a wick is not."""
    highs = [extremum(0, 100.0, "high"), extremum(10, 99.5, "high")]
    clean = flat_candles([99.0] * 12)
    assert len(build_trend_lines(highs, clean, scale_pct_per_bar=0.05)) == 1

    # Bar 5: the line is at 99.75; a green candle closes at 99.9 — a break.
    broken = flat_candles([99.0] * 12)
    broken[5] = colored_candle(broken[5].open_time, 99.5, 99.9)
    assert build_trend_lines(highs, broken, scale_pct_per_bar=0.05) == []

    # The same close above the line but the candle is red: not a break.
    red = flat_candles([99.0] * 12)
    red[5] = colored_candle(red[5].open_time, 100.2, 99.9)
    assert len(build_trend_lines(highs, red, scale_pct_per_bar=0.05)) == 1

    # Only the wick pokes through: the body stays below, not a break.
    wick = flat_candles([99.0] * 12)
    wick[5] = Candle(
        open_time=wick[5].open_time,
        open=99.0,
        high=101.0,
        low=98.5,
        close=99.0,
        volume=1000,
    )
    assert len(build_trend_lines(highs, wick, scale_pct_per_bar=0.05)) == 1


def test_an_interior_break_drops_the_low_line() -> None:
    """A low line is broken by a red candle closing below it; a green one is not."""
    lows = [extremum(0, 99.0, "low"), extremum(10, 99.5, "low")]
    clean = flat_candles([99.6] * 12)
    assert len(build_trend_lines(lows, clean, scale_pct_per_bar=0.05)) == 1

    # Bar 5: the line is at 99.25; a red candle closes at 99.1 — a break.
    broken = flat_candles([99.6] * 12)
    broken[5] = colored_candle(broken[5].open_time, 99.5, 99.1)
    assert build_trend_lines(lows, broken, scale_pct_per_bar=0.05) == []

    # A green candle closing below the line: the wrong colour, not a break.
    green = flat_candles([99.6] * 12)
    green[5] = colored_candle(green[5].open_time, 99.0, 99.1)
    assert len(build_trend_lines(lows, green, scale_pct_per_bar=0.05)) == 1


def test_the_extension_runs_from_the_second_point_to_the_break() -> None:
    """After the second point the line continues dashed until the break bar."""
    highs = [extremum(0, 100.0, "high"), extremum(10, 99.5, "high")]
    candles = flat_candles([99.0] * 16)
    # Bar 13: the line is at 99.35; a green candle closes at 99.6 — a break.
    candles[13] = colored_candle(candles[13].open_time, 99.3, 99.6)

    line = build_trend_lines(highs, candles, scale_pct_per_bar=0.05)[0]

    assert line.broken
    assert line.end_index == 13
    assert line.extension_end_at(12) == 12
    assert line.extension_end_at(13) == 13
    assert line.extension_end_at(15) == 13


def test_an_unbroken_line_extends_to_the_last_bar() -> None:
    highs = [extremum(0, 100.0, "high"), extremum(10, 99.5, "high")]
    candles = flat_candles([99.0] * 16)

    line = build_trend_lines(highs, candles, scale_pct_per_bar=0.05)[0]

    assert not line.broken
    assert line.end_index == 15
    assert line.extension_end_at(12) == 12
    assert line.extension_end_at(15) == 15


def test_the_line_is_known_only_from_the_confirmation_of_its_end() -> None:
    extrema = [extremum(0, 100.0, "high", confirm=2), extremum(10, 99.5, "high", confirm=12)]
    candles = flat_candles([99.0] * 12)

    line = build_trend_lines(extrema, candles, scale_pct_per_bar=0.05)[0]

    assert line.confirmed_index == 12
    assert not line.known_at(11)
    assert line.known_at(12)


def test_lines_of_a_prefix_match_lines_of_the_whole_series() -> None:
    candles = drifting_wave_candles(120)
    full_extrema = find_causal_extrema(candles, window=4, min_move_pct=0.5)
    full = build_trend_lines(full_extrema, candles, scale_pct_per_bar=0.05)
    assert full, "the synthetic wave must produce lines"

    for length in (40, 60, 90, 120):
        part = build_trend_lines(
            find_causal_extrema(candles[:length], window=4, min_move_pct=0.5),
            candles[:length],
            scale_pct_per_bar=0.05,
        )
        expected = [line for line in full if line.confirmed_index < length]
        assert len(part) == len(expected), f"prefix[:{length}]"
        for got, want in zip(part, expected, strict=True):
            assert (got.first, got.second) == (want.first, want.second)
            assert got.kind == want.kind
            assert got.angle_deg == pytest.approx(want.angle_deg)
            # The extension is known only up to the last bar of the prefix.
            if want.broken and want.end_index <= length - 1:
                assert (got.end_index, got.broken) == (want.end_index, True)
            else:
                assert (got.end_index, got.broken) == (length - 1, False)


def test_minor_extrema_do_not_take_part_in_lines() -> None:
    data = build_slice(drifting_wave_candles(120), timeframe="4h")
    major = {item["i"] for item in data["extrema"]}
    minor = {item["i"] for item in data["minor"]}

    assert data["lines"]
    assert minor - major, "the slice must have minor extrema of its own"
    for line in data["lines"]:
        assert line[0] in major and line[1] in major


def test_a_line_is_a_pair_of_extrema_with_its_confirmation_bar() -> None:
    data = build_slice(drifting_wave_candles(120), timeframe="4h")
    by_index = {item["i"]: item for item in data["extrema"]}

    for first, second, p_first, p_second, confirm, angle, kind, end in data["lines"]:
        assert first < second
        assert by_index[first]["kind"] == kind == by_index[second]["kind"]
        assert p_first == pytest.approx(by_index[first]["p"])
        assert p_second == pytest.approx(by_index[second]["p"])
        assert confirm == by_index[second]["confirm"]
        assert 20.0 <= angle <= 80.0
        assert end > second, "the dashed extension starts after the second point"
        if kind == "high":
            assert p_second < p_first, "a line of highs goes only down"
        else:
            assert p_second > p_first, "a line of lows goes only up"
    assert data["summary"]["lines_broken"] <= data["summary"]["lines"]


def test_several_pairs_to_one_point_give_one_extension() -> None:
    """A fan of dashed lines from one extremum is merged into one mean slope."""
    highs = [
        extremum(0, 100.0, "high"),
        extremum(4, 99.8, "high"),
        extremum(10, 99.5, "high"),
    ]
    candles = flat_candles([99.0] * 16)

    lines = build_trend_lines(highs, candles, scale_pct_per_bar=0.05)
    extensions = merge_extensions(lines, candles, scale_pct_per_bar=0.05)

    assert len(lines) == 3, "all three pairs are valid solid lines"
    # One extension per second point: bar 4 has one pair, bar 10 has two.
    assert [(ext.second.index, ext.sources) for ext in extensions] == [(4, 1), (10, 2)]
    ext = extensions[1]
    expected = ((99.5 - 100.0) / 10 + (99.5 - 99.8) / 6) / 2
    assert ext.slope_price_per_bar == pytest.approx(expected)


def test_the_extension_is_broken_by_the_opposite_colour() -> None:
    highs = [extremum(0, 100.0, "high"), extremum(10, 99.5, "high")]
    candles = flat_candles([99.0] * 18)
    # Mean slope -0.05/bar: at bar 14 the line is 99.3; a green close 99.5 breaks it.
    candles[14] = colored_candle(candles[14].open_time, 99.2, 99.5)

    ext = merge_extensions(
        build_trend_lines(highs, candles, scale_pct_per_bar=0.05),
        candles,
        scale_pct_per_bar=0.05,
    )[0]

    assert ext.broken
    assert ext.end_index == 14
    assert ext.extension_end_at(13) == 13
    assert ext.extension_end_at(17) == 14
    assert ext.price_at(14) == pytest.approx(99.3)


def test_extensions_of_a_prefix_match_extensions_of_the_whole_series() -> None:
    candles = drifting_wave_candles(120)
    full_lines = build_trend_lines(
        find_causal_extrema(candles, window=4, min_move_pct=0.5),
        candles,
        scale_pct_per_bar=0.05,
    )
    full = merge_extensions(full_lines, candles, scale_pct_per_bar=0.05)
    assert full

    for length in (40, 60, 90, 120):
        lines = build_trend_lines(
            find_causal_extrema(candles[:length], window=4, min_move_pct=0.5),
            candles[:length],
            scale_pct_per_bar=0.05,
        )
        part = merge_extensions(lines, candles[:length], scale_pct_per_bar=0.05)
        expected = [item for item in full if item.confirmed_index < length]
        assert len(part) == len(expected), f"prefix[:{length}]"
        for got, want in zip(part, expected, strict=True):
            assert got.second == want.second
            assert got.kind == want.kind
            assert got.sources == want.sources
            assert got.slope_price_per_bar == pytest.approx(want.slope_price_per_bar)
            if want.broken and want.end_index <= length - 1:
                assert (got.end_index, got.broken) == (want.end_index, True)
            else:
                assert (got.end_index, got.broken) == (length - 1, False)


def test_extensions_share_the_second_point_of_their_lines() -> None:
    data = build_slice(drifting_wave_candles(120), timeframe="4h")
    seconds = [item[0] for item in data["extensions"]]

    assert data["extensions"]
    assert len(seconds) == len(set(seconds)), "one extension per second point"
    for second, _price, _slope, angle, kind, end, sources in data["extensions"]:
        assert kind in ("high", "low")
        assert 20.0 <= angle <= 80.0
        assert sources >= 1
        assert end > second
    assert data["summary"]["extensions"] == len(data["extensions"])
    assert data["summary"]["extensions_broken"] <= data["summary"]["extensions"]


def test_the_page_draws_a_line_only_after_its_confirmation() -> None:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")

    assert "s.lines" in template
    assert "confirm > b" in template
    assert "s.extensions" in template


def test_build_substitutes_the_payload(tmp_path: Path) -> None:
    template = tmp_path / "page.html"
    template.write_text("<p>const DATA = " + PLACEHOLDER + ";</p>", encoding="utf-8")
    payload = tmp_path / "data.json"
    payload.write_text(json.dumps(PAYLOAD), encoding="utf-8")

    page = build(template, payload)

    assert page == "<p>const DATA = " + json.dumps(PAYLOAD) + ";</p>"


def test_a_missing_payload_key_is_an_error(tmp_path: Path) -> None:
    payload = tmp_path / "data.json"
    payload.write_text(json.dumps({"order": {}, "meta": {}}), encoding="utf-8")

    with pytest.raises(SystemExit):
        load_payload(payload)


def test_main_writes_the_page(tmp_path: Path) -> None:
    template = tmp_path / "page.html"
    template.write_text("<p>const DATA = " + PLACEHOLDER + ";</p>", encoding="utf-8")
    payload = tmp_path / "data.json"
    payload.write_text(json.dumps(PAYLOAD), encoding="utf-8")
    out = tmp_path / "out" / "page.html"

    code = main(
        ["--no-data", "--template", str(template), "--data", str(payload), "--out", str(out)]
    )

    assert code == 0
    assert out.read_text(encoding="utf-8") == "<p>const DATA = " + json.dumps(PAYLOAD) + ";</p>"


# ── entry signals (ADR-067) ───────────────────────────────────────────────────

TEST_CONFIG = {
    "window": 2,
    "min_move_pct": 0.4,
    "line_min_angle_deg": 20.0,
    "line_max_angle_deg": 80.0,
    "line_angle_scale_pct_per_bar": 0.05,
    "exclude_weekend": True,
}

# High extrema at 2 (100.0) and 7 (99.5); the high line is broken at 12:
# the line is 99.0 there, the green candle 98.5 -> 99.2 closes above it.
BREAK_PATTERN = [
    99.0, 99.0, 100.0, 99.0, 99.0, 99.0, 99.0, 99.5, 99.0, 99.0, 99.0, 99.0, 99.2,
]


def weekday_candles(
    prices: Sequence[float], *, step: timedelta = timedelta(hours=4)
) -> list[Candle]:
    """Flat-body candles; the clock skips Saturday and Sunday."""
    candles: list[Candle] = []
    moment = START
    for price in prices:
        while moment.weekday() >= 5:
            moment += step
        candles.append(
            Candle(
                open_time=moment,
                open=price,
                high=price * 1.0005,
                low=price * 0.9995,
                close=price,
                volume=1000,
            )
        )
        moment += step
    return candles


def break_series(
    offset: int = 0, tail: int = 45, *, step: timedelta = timedelta(hours=4)
) -> list[Candle]:
    """`offset` flat bars, the break pattern, the break candle, `tail` flat bars."""
    prices = [99.0] * offset + BREAK_PATTERN + [99.0] * tail
    candles = weekday_candles(prices, step=step)
    bar = candles[offset + 12]
    candles[offset + 12] = colored_candle(bar.open_time, 98.5, 99.2)
    return candles


def test_the_signal_is_the_break_of_the_dashed_line() -> None:
    candles = break_series()

    scan = scan_signals(candles, get_config("4h", TEST_CONFIG))

    assert len(scan.signals) == 1
    signal = scan.signals[0]
    assert (signal.break_index, signal.kind, signal.direction) == (12, "high", "BULLISH")
    assert signal.line_price == pytest.approx(99.0)
    assert signal.close == pytest.approx(99.2)
    assert signal.angle_deg == pytest.approx(63.55, abs=0.1)
    assert scan.broken_before_known == 0


def test_a_break_before_the_line_is_known_is_not_a_signal() -> None:
    """The break at bar 8 comes before the second extremum is confirmed at 9."""
    prices = [
        99.0, 99.0, 100.0, 99.0, 99.0, 99.0, 99.0, 99.5, 99.45, 98.9, 99.0, 99.0,
    ] + [99.0] * 10
    candles = weekday_candles(prices)
    bar = candles[8]
    candles[8] = colored_candle(bar.open_time, 99.2, 99.45)

    scan = scan_signals(candles, get_config("4h", TEST_CONFIG))

    assert scan.signals == ()
    assert scan.broken_before_known == 1


def test_the_signal_points_at_the_break_bar_and_carries_the_line() -> None:
    strategy = TrendsLevelsStrategy("4h", TEST_CONFIG)
    candles = break_series()

    signals = strategy.detect_signals(candles)

    assert len(signals) == 1
    signal = signals[0]
    assert signal.candle_index == 12
    assert signal.signal_type == "BULLISH"
    assert signal.timestamp == candles[12].open_time
    assert signal.price == pytest.approx(99.2)
    assert signal.metadata["line_kind"] == "high"
    assert signal.metadata["line_price"] == pytest.approx(99.0)
    assert signal.metadata["stop_offset"] == pytest.approx(0.2)
    assert signal.metadata["lines"][0]["kind"] == "high"


def test_the_entry_is_the_next_weekday_open_after_the_break() -> None:
    """A Friday break enters on the Monday open: weekend bars are skipped."""
    candles = break_series(offset=2, tail=45, step=timedelta(days=1))
    assert candles[14].open_time.weekday() == 4  # Friday, the break bar
    saturday_time = candles[14].open_time + timedelta(days=1)
    assert saturday_time.weekday() == 5
    candles.insert(
        15,
        Candle(
            open_time=saturday_time,
            open=200.0,
            high=200.5,
            low=199.5,
            close=200.0,
            volume=1000,
        ),
    )
    strategy = TrendsLevelsStrategy("4h", TEST_CONFIG)
    assert strategy.entry_bar(candles[15]) is False
    assert strategy.entry_bar(candles[14]) is True

    signals = strategy.detect_signals(candles)
    trades = strategy.execute_trades(candles)

    assert [item.candle_index for item in signals] == [14]
    assert len(trades) == 1
    trade = trades[0]
    assert trade.entry_index == 16
    assert trade.entry_time == candles[16].open_time
    assert trade.entry_time.weekday() == 0
    assert trade.raw_entry_price == pytest.approx(99.0)


def test_the_delayed_entry_is_clean_for_the_audit() -> None:
    candles = break_series(offset=2, tail=45, step=timedelta(days=1))
    saturday_time = candles[14].open_time + timedelta(days=1)
    candles.insert(
        15,
        Candle(
            open_time=saturday_time,
            open=200.0,
            high=200.5,
            low=199.5,
            close=200.0,
            volume=1000,
        ),
    )
    strategy = TrendsLevelsStrategy("4h", TEST_CONFIG)
    signals = strategy.detect_signals(candles)
    trades = strategy.execute_trades(candles)

    assert audit_causality(strategy, candles).clean
    assert live_parity_violations(strategy, candles) == []
    duration = timedelta(hours=4)  # the strategy timeframe, not the test bar step
    assert execution_violations(
        trades, signals, candles, bar_duration=duration, entry_bars=strategy.entry_bar
    ) == []
    # Without the hook the delayed entry is a violation: the audit checks it.
    assert [
        item.kind
        for item in execution_violations(trades, signals, candles, bar_duration=duration)
    ] == ["entry_without_prior_signal"]


def test_the_signals_of_a_prefix_match_the_signals_of_the_whole_series() -> None:
    strategy = TrendsLevelsStrategy("4h", TEST_CONFIG)
    candles = break_series()
    full = strategy.detect_signals(candles)
    assert full

    for length in (15, 20, 30, len(candles)):
        part = strategy.detect_signals(candles[:length])
        expected = [item for item in full if item.candle_index < length]
        assert [(item.candle_index, item.signal_type) for item in part] == [
            (item.candle_index, item.signal_type) for item in expected
        ], f"prefix[:{length}]"


# ── indicators (ADR-067) ──────────────────────────────────────────────────────


def test_ema_seeds_with_the_sma_and_is_causal() -> None:
    values = [1.0, 2.0, 3.0, 4.0, 5.0]

    ema = ema_series(values, 3)

    assert ema[:2] == [None, None]
    assert ema[2] == pytest.approx(2.0)
    assert ema[3] == pytest.approx(3.0)
    assert ema[4] == pytest.approx(4.0)
    assert ema_series(values[:4], 3)[3] == pytest.approx(ema[3])


def test_rsi_is_100_on_a_pure_rise_and_0_on_a_pure_fall() -> None:
    rising = [float(index) for index in range(1, 30)]
    falling = list(reversed(rising))

    assert rsi_series(rising, 14)[13] is None
    assert rsi_series(rising, 14)[14] == pytest.approx(100.0)
    assert rsi_series(falling, 14)[14] == pytest.approx(0.0)


def test_macd_line_and_signal_are_defined_only_after_their_warmup() -> None:
    values = [100.0 + index for index in range(60)]

    macd, signal_line, hist = macd_series(values)

    assert macd[24] is None and macd[25] is not None
    assert signal_line[32] is None and signal_line[33] is not None
    assert macd[33] is not None and signal_line[33] is not None
    assert hist[33] == pytest.approx(macd[33] - signal_line[33])
    assert macd[-1] is not None and macd[-1] > 0


def test_volume_ratio_uses_only_the_previous_bars() -> None:
    volumes = [100.0] * 20 + [200.0]

    assert volume_ratio(volumes, 19, 20) is None
    assert volume_ratio(volumes, 20, 20) == pytest.approx(2.0)


# ── direction study (ADR-067) ─────────────────────────────────────────────────


def test_the_study_measures_the_window_after_the_entry() -> None:
    candles = break_series()

    study = analyze_series(
        candles, ticker="TEST", timeframe="4h", config=get_config("4h", TEST_CONFIG)
    )

    assert len(study.signals) == 1
    row = study.signals[0]
    assert row.studied
    assert row.entry_time == candles[13].open_time
    assert row.entry_price == pytest.approx(99.0)
    assert row.bars == 30
    assert (row.up_bars, row.down_bars, row.flat_bars) == (0, 0, 30)
    assert row.mfe_pct == pytest.approx(row.mae_pct)
    assert row.right_mfe is False
    assert row.right_close is False
    assert row.right is False


def test_a_rising_window_gives_a_right_signal() -> None:
    candles = weekday_candles(BREAK_PATTERN)
    bar = candles[12]
    candles[12] = colored_candle(bar.open_time, 98.5, 99.2)
    moment = candles[-1].open_time + timedelta(hours=4)
    price = 99.0
    for _ in range(45):
        while moment.weekday() >= 5:
            moment += timedelta(hours=4)
        candles.append(colored_candle(moment, price, price + 0.2))
        price += 0.05
        moment += timedelta(hours=4)

    study = analyze_series(
        candles, ticker="TEST", timeframe="4h", config=get_config("4h", TEST_CONFIG)
    )

    row = study.signals[0]
    assert row.studied
    assert row.up_bars == 30
    assert row.right_mfe is True
    assert row.right_bars is True
    assert row.right_close is True
    assert row.right is True
    assert row.mfe_pct is not None and row.mae_pct is not None
    assert row.mfe_pct > row.mae_pct
    assert row.close_return_pct is not None and row.close_return_pct > 0


def test_the_factors_are_read_on_the_break_bar() -> None:
    candles = break_series(offset=200)

    study = analyze_series(
        candles, ticker="TEST", timeframe="4h", config=get_config("4h", TEST_CONFIG)
    )

    row = study.signals[0]
    assert row.studied
    assert row.volume_ratio == pytest.approx(1.0)
    assert row.above_ema100 is True
    assert row.above_ema200 is True
    assert row.rsi is not None
    assert row.macd_bullish is not None


# ── report (ADR-067) ──────────────────────────────────────────────────────────


def test_the_report_template_is_standalone() -> None:
    template = REPORT_TEMPLATE_PATH.read_text(encoding="utf-8")

    assert REPORT_PLACEHOLDER in template
    assert "const DATA = " + REPORT_PLACEHOLDER + ";" in template
    assert "http://" not in template and "https://" not in template
    assert "renderKpi" in template
    assert "renderFactors" in template
    assert "python -m src.strategies.trends_levels.report" in template


def test_the_report_payload_holds_totals_groups_and_factors() -> None:
    candles = break_series()
    study = analyze_series(
        candles, ticker="TEST", timeframe="4h", config=get_config("4h", TEST_CONFIG)
    )

    payload = build_report_payload([study], generated_at="2026-01-01T00:00:00+00:00")

    totals = payload["totals"]
    assert totals["all_signals"] == 1
    assert totals["studied"] == 1
    assert totals["right"] == 0
    assert totals["right_share"] == pytest.approx(0.0)
    assert payload["by_direction"][0]["label"].startswith("BULLISH")
    assert payload["by_direction"][0]["signals"] == 1
    assert {item["key"] for item in payload["factors"]} == {
        "volume",
        "ema100",
        "ema200",
        "macd",
        "rsi",
    }
    assert payload["signals"][0]["direction"] == "BULLISH"
    assert payload["horizons"][0]["bars"] == 5
    assert payload["series"][0]["signals"] == 1


def test_report_main_writes_the_page(tmp_path: Path) -> None:
    template = tmp_path / "report.html"
    template.write_text("<p>const DATA = " + REPORT_PLACEHOLDER + ";</p>", encoding="utf-8")
    payload = tmp_path / "data.json"
    payload.write_text(json.dumps(PAYLOAD), encoding="utf-8")
    out = tmp_path / "out" / "report.html"

    code = report_main(
        ["--no-data", "--template", str(template), "--data", str(payload), "--out", str(out)]
    )

    assert code == 0
    assert out.read_text(encoding="utf-8") == "<p>const DATA = " + json.dumps(PAYLOAD) + ";</p>"
