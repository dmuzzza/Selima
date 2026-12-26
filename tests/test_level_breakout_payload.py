"""Level-breakout page payload: causal levels in the page's wire format."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from src.backtest.level_breakout import LevelRules, build_causal_levels
from src.market_data.models import Candle
from src.visualization.level_breakout_payload import (
    build_slice,
    serialize_emas,
    serialize_levels,
)
from src.visualization.situation import find_body_extrema, restore_extrema, trading_candles

START = datetime(2026, 1, 5, 10, 0)
WINDOW = 15


def candles_from_closes(closes: list[float]) -> list[Candle]:
    bars: list[Candle] = []
    previous = closes[0]
    for index, close in enumerate(closes):
        open_ = close if index == 0 else (previous + close) / 2.0
        bars.append(
            Candle(
                open_time=START + timedelta(hours=4 * index),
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
    up = [100.0 + 0.5 * index for index in range(21)]
    down = [110.0 - 0.25 * step for step in range(1, 21)]
    again = [105.0 + 0.5 * step for step in range(1, 21)]
    return candles_from_closes(up + down + again)


def test_the_slice_carries_the_keys_the_page_reads() -> None:
    data = build_slice(breakout_series(), timeframe="4h")

    assert set(data) == {"bars", "extrema", "minor", "levels", "summary", "ema"}
    assert len(data["bars"]) == 61
    assert data["bars"][0][0] == int(START.timestamp() * 1000)


def test_the_summary_counts_what_the_levels_hold() -> None:
    data = build_slice(breakout_series(), timeframe="4h")
    levels = data["levels"]

    summary = data["summary"]
    assert summary["levels"] == len(levels)
    assert summary["points"] == sum(level["n"] for level in levels)
    assert summary["alive"] + summary["broken"] == len(levels)
    assert summary["highs"] + summary["lows"] == len(levels)
    assert summary["bars"] == len(data["bars"])


def test_every_level_keeps_the_points_behind_it() -> None:
    data = build_slice(breakout_series(), timeframe="4h")

    assert data["levels"], "the breakout series must build at least one level"
    for level in data["levels"]:
        assert level["pts"], "a level without points has no place to start"
        assert level["n"] == len(level["pts"])
        assert level["pts"][0]["i"] == level["i"]
        assert level["kind"] in {"high", "low"}


def test_a_broken_level_points_at_its_breakout_bar() -> None:
    candles = breakout_series()
    data = build_slice(candles, timeframe="4h")

    broken = [level for level in data["levels"] if level["breakI"] is not None]
    assert broken, "the breakout bar must break the 110 level"
    for level in broken:
        index = level["breakI"]
        assert level["breakT"] == int(candles[index].open_time.timestamp() * 1000)
        assert level["breakP"] == round(candles[index].close, 2)
        assert level["dir"] in {"up", "down"}


def test_the_payload_levels_are_the_causal_ones() -> None:
    candles = breakout_series()
    rules = LevelRules(window=WINDOW, min_move_pct=1.5, break_pct=0.3)

    rows = serialize_levels(build_causal_levels(candles, rules), candles)

    assert [row["p"] for row in rows] == [
        round(level.price, 2) for level in build_causal_levels(candles, rules)
    ]


def test_extrema_are_the_visual_context_of_the_slice() -> None:
    candles = breakout_series()
    trading, index_map = trading_candles(candles)

    data = build_slice(candles, timeframe="4h")
    expected = restore_extrema(
        find_body_extrema(trading, window=WINDOW, min_move_pct=1.5), index_map
    )

    assert len(data["extrema"]) == len(expected)
    assert data["extrema"][0]["i"] == expected[0].index


def test_the_ema_is_warmed_up_before_the_slice() -> None:
    closes = [100.0] * 300 + [100.0 + 0.5 * index for index in range(20)]

    payload = serialize_emas(closes, 20)

    assert payload["100"]["o"] == 0
    assert len(payload["100"]["v"]) == 20
    assert payload["100"]["v"][-1] > payload["100"]["v"][0]


def test_no_ema_without_enough_history() -> None:
    payload = serialize_emas([100.0] * 30, 20)

    assert payload == {}, "a 200-bar average cannot be drawn from 30 bars"


def test_the_page_is_rebuilt_from_the_saved_payload(tmp_path: Path) -> None:
    from scripts.situation_levels import PLACEHOLDER, main

    template = tmp_path / "page.html"
    template.write_text("<p>const DATA = " + PLACEHOLDER + ";</p>", encoding="utf-8")
    payload = tmp_path / "data.json"
    payload.write_text(
        json.dumps({"order": {"tickers": ["SBER"]}, "meta": {"visible": 300}, "tickers": {}}),
        encoding="utf-8",
    )
    out = tmp_path / "out" / "page.html"

    code = main(
        ["--no-data", "--template", str(template), "--data", str(payload), "--out", str(out)]
    )

    assert code == 0
    assert "const DATA = {" in out.read_text(encoding="utf-8")
