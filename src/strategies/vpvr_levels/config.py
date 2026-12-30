"""VPVR Levels configuration (ADR-069).

The numbers live in `config/vpvr_levels.json`: one source for the strategy and
its page. The model is a workspace: the entry and exit rules are not defined
yet, so TP/SL are not in the config. The `vpvr_levels` block in
`config/tp_sl.json` only keeps the strategy constructible (the base class
resolves an exit policy in `__init__`); it carries no numbers.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = ROOT / "config" / "vpvr_levels.json"


class VpvrLevelsConfigError(ValueError):
    """The VPVR Levels config is missing a section or a timeframe."""


@lru_cache(maxsize=1)
def load_raw(path: str | None = None) -> dict:
    """Read `config/vpvr_levels.json` once."""
    config_path = Path(path) if path else CONFIG_PATH
    return json.loads(config_path.read_text(encoding="utf-8"))


def _number(block: dict, key: str, *, where: str) -> float:
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VpvrLevelsConfigError(f"{where}.{key}: expected a number, got {value!r}")
    return float(value)


def _timeframe_block(table: dict, timeframe: str, *, name: str, path: str | None) -> dict:
    block = table.get(timeframe)
    if block is None:
        raise VpvrLevelsConfigError(
            f"{path or CONFIG_PATH}: no {name} for timeframe '{timeframe}'; "
            f"known: {', '.join(sorted(table)) or '<none>'}"
        )
    if not isinstance(block, dict):
        raise VpvrLevelsConfigError(f"{name}.{timeframe}: expected an object")
    return block


def get_default_config(timeframe: str, path: str | None = None) -> dict:
    """Flatten the JSON into the dict `BaseStrategy` and the strategy expect."""
    raw = load_raw(path)
    series = raw.get("series") or {}
    extrema = raw.get("extrema") or {}
    minor = extrema.get("minor") or {}
    poc = raw.get("poc") or {}
    position = raw.get("position") or {}
    tf = _timeframe_block(
        series.get("timeframes") or {}, timeframe, name="series thresholds", path=path
    )
    extrema_tf = _timeframe_block(
        extrema.get("timeframes") or {}, timeframe, name="extrema thresholds", path=path
    )
    minor_tf = _timeframe_block(
        minor.get("timeframes") or {}, timeframe, name="minor thresholds", path=path
    )
    poc_tf = _timeframe_block(
        poc.get("timeframes") or {}, timeframe, name="poc thresholds", path=path
    )
    return {
        # Portfolio
        "initial_balance": float(position.get("initial_balance", 100_000.0)),
        "position_size_percent": float(position.get("position_size_percent", 100.0)),
        "allow_short": bool(position.get("allow_short", True)),
        # Weekend sessions are noise for this model: the bars are dropped from
        # the series on both sides, not only from the page (ADR-064, ADR-069).
        "exclude_weekend": bool(series.get("exclude_weekend", True)),
        # Placeholder for the model: the profile window is set per timeframe,
        # the entry rule is not defined yet.
        "profile_window_bars": int(
            _number(tf, "profile_window_bars", where=f"series.timeframes.{timeframe}")
        ),
        # Body extrema of the page: the same causal rule as trends_levels
        # (ADR-064) — a body turn that clears `min_move_pct` against `window`
        # bars on both sides, confirmed `window` bars after it.
        "window": int(extrema.get("window", 15)),
        "min_move_pct": _number(
            extrema_tf, "min_move_pct", where=f"extrema.timeframes.{timeframe}"
        ),
        # Minor extrema: the small-scale picture the page draws as white dots.
        "minor_window": int(minor.get("window", 5)),
        "minor_min_move_pct": _number(
            minor_tf, "min_move_pct", where=f"extrema.minor.timeframes.{timeframe}"
        ),
        # Causal POC and value area: the profile of the last `poc_window`
        # trading bars, binned on an absolute grid with `poc_step_pct` of the
        # first close (ADR-069).
        "poc_window": int(poc.get("window", 70)),
        "poc_step_pct": _number(
            poc_tf, "step_pct", where=f"poc.timeframes.{timeframe}"
        ),
        "poc_value_area_pct": float(poc.get("value_area_pct", 0.7)),
        "poc_smooth_bins": int(poc.get("smooth_bins", 0)),
        # POC of the senior timeframe, drawn as a red step line. The value is
        # applied only from the close of the senior bar that produced it.
        "poc_senior_enabled": bool((poc.get("senior") or {}).get("enabled", False)),
        "poc_senior_window": int((poc.get("senior") or {}).get("window", 70)),
        "poc_senior_timeframe": ((poc.get("senior") or {}).get("timeframes") or {}).get(
            timeframe
        ),
        "poc_senior_color": str((poc.get("senior") or {}).get("color", "#ff3b30")),
    }


def get_config(timeframe: str, custom_config: dict | None = None) -> dict:
    """Build the configuration for a concrete timeframe."""
    config = get_default_config(timeframe)
    if custom_config:
        config.update(custom_config)
    return config
