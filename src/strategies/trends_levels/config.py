"""Trends Levels configuration (ADR-064).

The numbers live in `config/trends_levels.json`: one source for the strategy and
its page. The model is a workspace: extrema rules are set, entry and exit rules
are not defined yet, so TP/SL are not in the config. The `trends_levels` block
in `config/tp_sl.json` only keeps the strategy constructible (the base class
resolves an exit policy in `__init__`); it carries no numbers.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = ROOT / "config" / "trends_levels.json"


class TrendsLevelsConfigError(ValueError):
    """The Trends Levels config is missing a section or a timeframe."""


@lru_cache(maxsize=1)
def load_raw(path: str | None = None) -> dict:
    """Read `config/trends_levels.json` once."""
    config_path = Path(path) if path else CONFIG_PATH
    return json.loads(config_path.read_text(encoding="utf-8"))


def _number(block: dict, key: str, *, where: str) -> float:
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TrendsLevelsConfigError(f"{where}.{key}: expected a number, got {value!r}")
    return float(value)


def _timeframe_block(table: dict, timeframe: str, *, name: str, path: str | None) -> dict:
    block = table.get(timeframe)
    if block is None:
        raise TrendsLevelsConfigError(
            f"{path or CONFIG_PATH}: no {name} for timeframe '{timeframe}'; "
            f"known: {', '.join(sorted(table)) or '<none>'}"
        )
    if not isinstance(block, dict):
        raise TrendsLevelsConfigError(f"{name}.{timeframe}: expected an object")
    return block


def get_default_config(timeframe: str, path: str | None = None) -> dict:
    """Flatten the JSON into the dict `BaseStrategy` and the strategy expect."""
    raw = load_raw(path)
    extrema = raw.get("extrema") or {}
    minor = extrema.get("minor") or {}
    lines = raw.get("lines") or {}
    levels = raw.get("levels") or {}
    position = raw.get("position") or {}
    tf = _timeframe_block(
        extrema.get("timeframes") or {}, timeframe, name="extrema thresholds", path=path
    )
    minor_tf = _timeframe_block(
        minor.get("timeframes") or {}, timeframe, name="minor thresholds", path=path
    )
    levels_tf = _timeframe_block(
        levels.get("timeframes") or {}, timeframe, name="levels thresholds", path=path
    )
    return {
        # Portfolio
        "initial_balance": float(position.get("initial_balance", 100_000.0)),
        "position_size_percent": float(position.get("position_size_percent", 100.0)),
        "allow_short": bool(position.get("allow_short", True)),
        # Extrema of the model: a body turn that clears `min_move_pct` against
        # `window` bars on both sides (ADR-041, ADR-042).
        "window": int(extrema.get("window", 15)),
        # Weekend sessions are noise for this model: the bars are dropped from
        # the series on both sides, not only from the extrema (ADR-064).
        "exclude_weekend": bool(extrema.get("exclude_weekend", True)),
        "min_move_pct": _number(tf, "min_move_pct", where=f"extrema.timeframes.{timeframe}"),
        # Minor extrema: the small-scale picture the page draws as white dots.
        "minor_window": int(minor.get("window", 5)),
        "minor_min_move_pct": _number(
            minor_tf, "min_move_pct", where=f"extrema.minor.timeframes.{timeframe}"
        ),
        # Trend lines (ADR-065): pairs of same-kind extrema, angle 20..80 degrees
        # measured from the data with a fixed scale (0.05 %/bar = 45 degrees),
        # so the zoom of the page cannot change which lines are valid.
        "line_min_angle_deg": _number(lines, "min_angle_deg", where="lines"),
        "line_max_angle_deg": _number(lines, "max_angle_deg", where="lines"),
        "line_angle_scale_pct_per_bar": _number(
            lines, "angle_scale_pct_per_bar", where="lines"
        ),
        # Horizontal levels (ADR-066): the causal builder of level_breakout uses
        # the same window and min_move_pct as extrema; the rest is here.
        "level_break_pct": _number(
            levels_tf, "break_pct", where=f"levels.timeframes.{timeframe}"
        ),
        "level_merge_tolerance_pct": _number(
            levels, "merge_tolerance_pct", where="levels"
        ),
        "level_max_span_bars": int(
            _number(levels, "max_span_bars", where="levels")
        ),
    }


def get_config(timeframe: str, custom_config: dict | None = None) -> dict:
    """Build the configuration for a concrete timeframe."""
    config = get_default_config(timeframe)
    if custom_config:
        config.update(custom_config)
    return config
