"""Payload of the level-breakout page: causal levels and zones plus the context.

Levels and zones come from `build_causal_structure` with the numbers of
`config/level_breakout.json` (ADR-054, ADR-057), so the page shows the same
lines and bands the strategy trades. Bars, extrema and minor extrema are the
context the page draws around them, in the wire format the page already reads.
"""

from __future__ import annotations

from collections.abc import Sequence

from src.backtest.level_breakout import (
    CausalLevel,
    CausalZone,
    LevelRules,
    build_causal_structure,
)
from src.market_data.models import Candle
from src.strategies.level_breakout.config import get_default_config
from src.visualization.situation import (
    MINOR,
    BodyExtremum,
    find_body_extrema,
    restore_extrema,
    trading_candles,
)

MINOR_WINDOW = 5
MINOR_THRESHOLDS: dict[str, float] = {"1h": 0.4, "4h": 0.6, "1d": 1.2}
FALLBACK_MINOR_PCT = 0.6
HIGH = "high"
LOW = "low"


def rules_for(timeframe: str) -> LevelRules:
    """Level numbers of the strategy config for one timeframe."""
    config = get_default_config(timeframe)
    return LevelRules(
        window=int(config["window"]),
        min_move_pct=float(config["min_move_pct"]),
        break_pct=float(config["break_pct"]),
        merge_tolerance_pct=float(config["merge_tolerance_pct"]),
        max_span_bars=int(config["max_span_bars"]),
    )


def _ms(candle: Candle) -> int:
    return int(candle.open_time.timestamp() * 1000)


def serialize_bars(candles: Sequence[Candle]) -> list[list[float]]:
    """[epoch_ms, open, high, low, close, volume] — the page's wire format."""
    return [
        [
            _ms(candle),
            candle.open,
            candle.high,
            candle.low,
            candle.close,
            candle.volume,
        ]
        for candle in candles
    ]


def serialize_extrema(extrema: Sequence[BodyExtremum]) -> list[dict]:
    return [
        {
            "i": item.index,
            "t": int(item.time.timestamp() * 1000),
            "p": item.price,
            "kind": item.kind,
        }
        for item in extrema
    ]


def serialize_levels(
    levels: Sequence[CausalLevel], candles: Sequence[Candle]
) -> list[dict]:
    """One line per causal level; `pts` keeps the extrema behind it."""
    rows: list[dict] = []
    for level in levels:
        break_index = level.break_index
        rows.append(
            {
                "i": level.start_index,
                "t": _ms(candles[level.start_index]),
                "p": round(level.price, 2),
                "kind": HIGH if level.is_high else LOW,
                "n": level.members,
                "pts": [
                    {"i": index, "t": _ms(candles[index]), "p": round(price, 2)}
                    for index, price in level.member_points
                ],
                "breakI": break_index,
                "breakT": _ms(candles[break_index]) if break_index is not None else None,
                "breakP": (
                    round(candles[break_index].close, 2) if break_index is not None else None
                ),
                "dir": level.break_direction,
                "zone": level.zone_index,
            }
        )
    return rows


def serialize_zones(
    zones: Sequence[CausalZone], candles: Sequence[Candle]
) -> list[dict]:
    """One band per zone: `lo`/`hi` are the boundaries the page fills in."""
    rows: list[dict] = []
    for zone in zones:
        break_index = zone.break_index
        rows.append(
            {
                "lo": round(zone.lo, 2),
                "hi": round(zone.hi, 2),
                "kind": HIGH if zone.is_high else LOW,
                "i": zone.start_index,
                "t": _ms(candles[zone.start_index]),
                "n": zone.members,
                "pts": [
                    {"i": index, "t": _ms(candles[index]), "p": round(price, 2)}
                    for index, price in zone.member_points
                ],
                "breakI": break_index,
                "breakT": _ms(candles[break_index]) if break_index is not None else None,
                "breakP": (
                    round(candles[break_index].close, 2) if break_index is not None else None
                ),
                "dir": zone.break_direction,
            }
        )
    return rows


def summarize(
    levels: Sequence[CausalLevel],
    zones: Sequence[CausalZone],
    bars: int,
    minor: int,
    anomalous: int,
) -> dict:
    return {
        "levels": len(levels),
        "points": sum(level.members for level in levels),
        "alive": sum(1 for level in levels if level.alive),
        "broken": sum(1 for level in levels if not level.alive),
        "highs": sum(1 for level in levels if level.is_high),
        "lows": sum(1 for level in levels if not level.is_high),
        "zones": len(zones),
        "bars": bars,
        "minor": minor,
        "anomalous": anomalous,
    }


def build_slice(
    candles: Sequence[Candle],
    *,
    timeframe: str,
    minor_pct: float | None = None,
) -> dict:
    """One timeframe of the payload: bars, levels, zones, context."""
    rules = rules_for(timeframe)
    levels, zones = build_causal_structure(candles, rules)
    trading, index_map = trading_candles(candles)
    extrema = restore_extrema(
        find_body_extrema(trading, window=rules.window, min_move_pct=rules.min_move_pct),
        index_map,
    )
    if minor_pct is None:
        minor_pct = MINOR_THRESHOLDS.get(timeframe, FALLBACK_MINOR_PCT)
    minor = restore_extrema(
        find_body_extrema(
            trading, window=MINOR_WINDOW, min_move_pct=minor_pct, scale=MINOR
        ),
        index_map,
    )
    return {
        "bars": serialize_bars(candles),
        "extrema": serialize_extrema(extrema),
        "minor": serialize_extrema(minor),
        "levels": serialize_levels(levels, candles),
        "zones": serialize_zones(zones, candles),
        "summary": summarize(
            levels, zones, len(candles), len(minor), len(candles) - len(trading)
        ),
    }
