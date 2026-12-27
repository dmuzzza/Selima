"""Level breakout configuration (ADR-054).

The numbers live in `config/level_breakout.json`: one source for the snapshot
generator and the strategy. TP/SL are not in `config/tp_sl.json` yet: the model
is raw and changes often, and numbers there would read as frozen parameters by
`evaluate`. The `by_rule` block in `tp_sl.json` only names the exit rule.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = ROOT / "config" / "level_breakout.json"


class LevelBreakoutConfigError(ValueError):
    """The level breakout config is missing a section or a timeframe."""


@lru_cache(maxsize=1)
def load_raw(path: str | None = None) -> dict:
    """Read `config/level_breakout.json` once."""
    config_path = Path(path) if path else CONFIG_PATH
    return json.loads(config_path.read_text(encoding="utf-8"))


def _lookup(table: dict, timeframe: str, *, name: str, path: str | None) -> object:
    block = table.get(timeframe)
    if block is None:
        raise LevelBreakoutConfigError(
            f"{path or CONFIG_PATH}: no {name} for timeframe '{timeframe}'; "
            f"known: {', '.join(sorted(table)) or '<none>'}"
        )
    return block


def get_default_config(timeframe: str, path: str | None = None) -> dict:
    """Flatten the JSON into the dict `BaseStrategy` and the strategy expect."""
    raw = load_raw(path)
    levels = raw.get("levels") or {}
    exits = raw.get("exits") or {}
    filters = raw.get("filters") or {}
    position = raw.get("position") or {}
    tf = _lookup(levels.get("timeframes") or {}, timeframe, name="level thresholds", path=path)
    if not isinstance(tf, dict):
        raise LevelBreakoutConfigError(f"levels.timeframes.{timeframe}: expected an object")
    tp_value = _lookup(
        exits.get("tp_percent_by_timeframe") or {}, timeframe, name="take profit", path=path
    )
    if isinstance(tp_value, bool) or not isinstance(tp_value, (int, float)):
        raise LevelBreakoutConfigError(f"exits.tp_percent_by_timeframe.{timeframe}: expected a number")
    lock_value = _lookup(
        exits.get("stop_lock_by_timeframe") or {}, timeframe, name="stop lock", path=path
    )
    if isinstance(lock_value, bool) or not isinstance(lock_value, (int, float)):
        raise LevelBreakoutConfigError(
            f"exits.stop_lock_by_timeframe.{timeframe}: expected a number"
        )
    parts = exits.get("tp_parts", 1)
    if isinstance(parts, bool) or not isinstance(parts, int) or parts < 1:
        raise LevelBreakoutConfigError(f"exits.tp_parts: expected a positive integer, got {parts!r}")
    return {
        # Portfolio
        "initial_balance": float(position.get("initial_balance", 100_000.0)),
        "position_size_percent": float(position.get("position_size_percent", 100.0)),
        "allow_short": bool(position.get("allow_short", True)),
        # Levels
        "window": int(levels.get("window", 15)),
        "min_move_pct": float(tf["min_move_pct"]),
        "break_pct": float(tf["break_pct"]),
        "merge_tolerance_pct": float(levels.get("merge_tolerance_pct", 0.4)),
        "max_span_bars": int(levels.get("max_span_bars", 150)),
        # Exits. The keys must not be `tp_percent`/`sl_percent`: those names
        # belong to the ExitPolicy contract and an explicit pair there wins over
        # config/tp_sl.json (ADR-019). The stop sits at the level, not at a percent.
        "stop_bps": float(exits.get("stop_bps", 10.0)),
        "take_profit_percent": float(tp_value),
        "tp_multiplier": float(exits.get("tp_multiplier", 1.0)),
        # Split takes (ADR-058): `tp_parts` equal parts with takes at
        # `tp_parts` equal steps of the target, and the stop lock after the
        # second take as a percent of the entry fill.
        "tp_parts": parts,
        "stop_lock_pct": float(lock_value),
        # Filters
        "gap_max_pct": float(filters.get("gap_max_pct", 1.0)),
        "counter_level_pct": float(filters.get("counter_level_pct", 0.5)),
    }


def get_config(timeframe: str, custom_config: dict | None = None) -> dict:
    """Build the configuration for a concrete timeframe."""
    config = get_default_config(timeframe)
    if custom_config:
        config.update(custom_config)
    return config
