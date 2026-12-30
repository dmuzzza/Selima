"""VPVR Levels workspace: config, strategy contract and the empty page (ADR-069)."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.backtest.causality import audit_causality, live_parity_violations
from src.market_data.models import Candle
from src.strategies.strategy_registry import get_available_strategies, get_strategy_class
from src.strategies.vpvr_levels import VpvrLevelsStrategy
from src.strategies.vpvr_levels.config import (
    VpvrLevelsConfigError,
    get_config,
    get_default_config,
)
from src.strategies.vpvr_levels.page import (
    PLACEHOLDER,
    TEMPLATE_PATH,
    build,
    build_slice,
    load_payload,
    without_weekend,
)
from src.strategies.vpvr_levels.poc import (
    causal_poc,
    dense_profile,
    distribute,
    last_profile,
    nice_step,
    pick_poc,
    project_senior_poc,
    step_for,
    value_area,
)
from src.strategies.vpvr_levels.strategy import is_weekend_bar

START = datetime(2026, 1, 5, 10)  # Monday
PAYLOAD = {"order": {"tickers": ["SBER"]}, "meta": {"visible": 300}, "tickers": {}}


def wave_candles(count: int) -> list[Candle]:
    """4h weekday candles of a smooth wave."""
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


# ── config ────────────────────────────────────────────────────────────────────


def test_the_config_is_one_source_per_timeframe() -> None:
    config = get_default_config("4h")

    assert config["exclude_weekend"] is True
    assert config["profile_window_bars"] == 200
    assert config["window"] == 15
    assert config["min_move_pct"] == pytest.approx(1.5)
    assert config["minor_window"] == 5
    assert config["minor_min_move_pct"] == pytest.approx(0.6)
    assert config["poc_senior_enabled"] is True
    assert config["poc_senior_timeframe"] == "1d"
    assert config["poc_senior_window"] == 70
    assert config["poc_senior_color"] == "#ff3b30"
    assert get_default_config("1h")["poc_senior_timeframe"] == "4h"
    assert get_default_config("1d")["poc_senior_timeframe"] == "1w"
    assert get_default_config("1h")["profile_window_bars"] == 300
    assert get_default_config("1d")["profile_window_bars"] == 120


def test_an_unknown_timeframe_raises() -> None:
    with pytest.raises(VpvrLevelsConfigError, match="no series thresholds"):
        get_default_config("7m")


def test_a_custom_config_overrides_the_file() -> None:
    config = get_config("4h", {"profile_window_bars": 50, "allow_short": False})

    assert config["profile_window_bars"] == 50
    assert config["allow_short"] is False


# ── strategy contract ─────────────────────────────────────────────────────────


def test_the_strategy_is_registered() -> None:
    assert get_available_strategies()["vpvr_levels"] == "VPVR Levels"
    assert get_strategy_class("vpvr_levels") is VpvrLevelsStrategy


def test_the_live_methods_are_inherited() -> None:
    """Backtest and live share the engine: the strategy writes only detect_signals."""
    for name in ("execute_trades", "check_last_signal", "execute_live_trades"):
        assert name not in VpvrLevelsStrategy.__dict__


def test_the_workspace_emits_no_signals_yet() -> None:
    strategy = VpvrLevelsStrategy("4h")

    assert strategy.detect_signals(wave_candles(120)) == []
    assert strategy.signals == []
    assert strategy.min_candles == strategy.profile_window_bars + 1


def test_the_strategy_is_causal_on_both_paths() -> None:
    strategy = VpvrLevelsStrategy("4h")
    candles = wave_candles(120)

    report = audit_causality(strategy, candles)
    assert report.clean
    assert live_parity_violations(strategy, candles) == []


def test_weekend_bars_are_not_entry_bars() -> None:
    strategy = VpvrLevelsStrategy("4h")
    saturday = Candle(
        open_time=datetime(2026, 1, 10, 10),  # Saturday
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1000,
    )
    weekday = wave_candles(1)[0]

    assert is_weekend_bar(saturday)
    assert strategy.entry_bar(saturday) is False
    assert strategy.entry_bar(weekday) is True


# ── page ──────────────────────────────────────────────────────────────────────


def test_the_template_draws_candles_volume_and_extrema() -> None:
    page = TEMPLATE_PATH.read_text(encoding="utf-8")

    assert PLACEHOLDER in page
    assert "const DATA = " + PLACEHOLDER + ";" in page
    assert "if (!DATA) {" in page
    assert "python -m src.strategies.vpvr_levels.page" in page
    # Extrema of the page are back (ADR-064): major dots and minor dots.
    assert "for (const ex of s.extrema || [])" in page
    assert "if (state.minorOn && s.minor)" in page
    assert "const poc = s.poc || [];" in page
    assert "const senior = s.poc_senior || [];" in page
    assert "const prof = s.profile || [];" in page
    # The model is still not set: no levels, no lines, no zones, no trades.
    for gone in ("bandsOf", "s.lines", "s.extensions", "s.zones",
                 "breakoutTrades", "level_split_tp"):
        assert gone not in page, gone


def test_the_slice_holds_bars_extrema_poc_and_the_summary() -> None:
    data = build_slice(wave_candles(120), timeframe="4h")

    assert set(data) == {
        "bars", "extrema", "minor", "poc", "poc_senior", "profile", "summary"
    }
    assert len(data["bars"]) == 120
    assert data["summary"]["bars"] == 120
    assert data["summary"]["weekend"] == 0
    assert data["summary"]["profile_window_bars"] == 200
    assert data["summary"]["window"] == 15
    assert data["summary"]["min_move_pct"] == pytest.approx(1.5)
    assert data["summary"]["extrema"] == len(data["extrema"])
    assert data["summary"]["highs"] + data["summary"]["lows"] == len(data["extrema"])
    assert data["summary"]["poc_window"] == 70
    assert data["summary"]["poc_bars"] == len(data["poc"]) == 120 - 70 + 1
    assert data["poc"][0]["i"] == 69
    assert data["profile"]
    assert len(data["bars"][0]) == 6


def test_the_slice_has_no_weekend_bars() -> None:
    candles = wave_candles(120)
    saturday = Candle(
        open_time=datetime(2026, 1, 10, 12),  # Saturday
        open=200.0,
        high=200.5,
        low=199.5,
        close=200.0,
        volume=1000,
    )
    noisy = list(candles)
    noisy.insert(10, saturday)

    data = build_slice(noisy, timeframe="4h")

    assert len(data["bars"]) == 120
    assert all(
        datetime.fromtimestamp(bar[0] / 1000).weekday() < 5 for bar in data["bars"]
    )
    assert data["summary"]["weekend"] == 1


def test_without_weekend_counts_the_dropped_bars() -> None:
    kept, dropped = without_weekend(wave_candles(10))

    assert dropped == 0
    assert len(kept) == 10


def test_the_page_builds_from_a_saved_payload(tmp_path: Path) -> None:
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps(PAYLOAD), encoding="utf-8")

    page = build(TEMPLATE_PATH, payload)

    assert PLACEHOLDER not in page
    assert '"tickers": ["SBER"]' in page
    assert load_payload(payload) == payload.read_text(encoding="utf-8")


def test_a_payload_without_keys_is_rejected(tmp_path: Path) -> None:
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps({"order": {}}), encoding="utf-8")

    with pytest.raises(SystemExit, match="missing payload keys"):
        load_payload(payload)


def test_a_template_without_the_placeholder_is_rejected(tmp_path: Path) -> None:
    template = tmp_path / "template.html"
    template.write_text("<html></html>", encoding="utf-8")
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps(PAYLOAD), encoding="utf-8")

    with pytest.raises(SystemExit, match="placeholder"):
        build(template, payload)


# ── causal POC ────────────────────────────────────────────────────────────────


def range_candles(count: int, low: float = 100.0, high: float = 101.0, volume: int = 100) -> list[Candle]:
    return [
        Candle(
            open_time=START + timedelta(hours=i),
            open=low,
            high=high,
            low=low,
            close=high,
            volume=volume,
        )
        for i in range(count)
    ]


def test_nice_step_rounds_to_one_two_five() -> None:
    assert nice_step(2.8) == pytest.approx(2.0)
    assert nice_step(7.0) == pytest.approx(5.0)
    assert nice_step(0.13) == pytest.approx(0.1)


def test_the_step_is_a_percent_of_the_reference_price() -> None:
    assert step_for(1000.0, 0.25) == pytest.approx(2.0)
    with pytest.raises(ValueError, match="step_pct"):
        step_for(1000.0, 0.0)


def test_a_bar_spreads_its_volume_by_overlap() -> None:
    candle = Candle(
        open_time=START, open=10.5, high=11.5, low=10.5, close=11.5, volume=100
    )

    shares = distribute(candle, step=1.0)

    assert shares == {10: pytest.approx(50.0), 11: pytest.approx(50.0)}


def test_a_zero_volume_bar_gives_no_profile() -> None:
    candle = Candle(open_time=START, open=10.0, high=11.0, low=10.0, close=11.0, volume=0)

    assert distribute(candle, step=1.0) == {}
    assert dense_profile([candle], step=1.0) == []


def test_the_poc_tie_goes_to_the_lower_bin() -> None:
    assert pick_poc([5.0, 5.0, 1.0]) == 0


def test_the_value_area_grows_by_the_heavier_neighbour() -> None:
    low, high = value_area([0.0, 10.0, 50.0, 20.0, 0.0], 2, 0.7)

    assert (low, high) == (2, 3)


def test_the_first_bars_have_no_poc() -> None:
    found = causal_poc(range_candles(10), window=4, step_pct=1.0)

    assert [item.index for item in found] == list(range(3, 10))


def test_the_poc_of_a_prefix_matches_the_whole_series() -> None:
    """Prefix invariance: cutting the series cannot change a level of a kept bar."""
    candles = wave_candles(120)
    full = causal_poc(candles, window=20, step_pct=0.5)
    for length in range(20, len(candles) + 1):
        part = causal_poc(candles[:length], window=20, step_pct=0.5)
        expected = [item for item in full if item.index < length]
        assert part == expected, f"prefix[:{length}]"


def test_the_poc_is_the_heaviest_bin_and_the_area_surrounds_it() -> None:
    candles = range_candles(30, low=100.0, high=101.0, volume=100)
    candles[-5] = Candle(
        open_time=candles[-5].open_time,
        open=105.0,
        high=106.0,
        low=105.0,
        close=106.0,
        volume=1000,
    )

    found = causal_poc(candles, window=10, step_pct=1.0)

    last = found[-1]
    assert last.val <= last.poc <= last.vah
    assert last.poc == pytest.approx(105.5)  # centre of bin [105, 106)
    # 1000 of 1900 is below the 70 % share, so the area also takes the next bin.
    assert last.val == pytest.approx(100.0)
    assert last.vah == pytest.approx(106.0)


def test_the_senior_poc_is_published_only_after_the_senior_bar_closes() -> None:
    senior = []
    for i in range(12):
        low = 100.0 if i < 6 else 200.0
        senior.append(
            Candle(
                open_time=START + timedelta(hours=4 * i),
                open=low,
                high=low + 1.0,
                low=low,
                close=low + 1.0,
                volume=100,
            )
        )
    junior = [
        Candle(
            open_time=START + timedelta(hours=i),
            open=100.0,
            high=101.0,
            low=100.0,
            close=101.0,
            volume=100,
        )
        for i in range(48)
    ]

    changes = project_senior_poc(
        junior,
        senior,
        junior_duration=timedelta(hours=1),
        senior_duration=timedelta(hours=4),
        window=2,
        step_pct=1.0,
    )

    # The first senior POC (senior bar 1) is published at its close (+8 h):
    # the junior bar closing at +8 h is index 7, nothing earlier sees it.
    assert changes[0]["i"] == 7
    assert changes[0]["p"] == pytest.approx(100.5)
    # The heavy 200 zone appears once the senior bar 7 closes (+32 h): index 31.
    assert any(item["i"] == 31 and item["p"] == pytest.approx(200.5) for item in changes)


def test_an_empty_senior_series_gives_no_projection() -> None:
    assert project_senior_poc(
        wave_candles(10),
        [],
        junior_duration=timedelta(hours=4),
        senior_duration=timedelta(days=1),
    ) == []


def test_the_slice_holds_the_senior_poc_when_senior_candles_are_given() -> None:
    junior = wave_candles(900)
    senior = [
        Candle(
            open_time=START + timedelta(days=i),
            open=100.0,
            high=105.0,
            low=100.0,
            close=105.0,
            volume=1000,
        )
        for i in range(120)
    ]

    data = build_slice(junior, timeframe="4h", senior_candles=senior)

    assert data["poc_senior"]
    assert data["summary"]["poc_senior_timeframe"] == "1d"
    assert data["summary"]["poc_senior_bars"] == len(data["poc_senior"])


def test_the_last_profile_covers_the_last_window() -> None:
    candles = range_candles(30, low=100.0, high=101.0, volume=100)

    profile = last_profile(candles, window=10, step_pct=1.0)

    assert profile == [[pytest.approx(100.5), pytest.approx(1000.0)]]
