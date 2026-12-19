"""Current-situation snapshot: body extrema and levels for a few tickers (ADR-042).

    uv run python scripts/situation.py --tickers MGNT,T,VTBR --tf 1h,4h,1d

Reads PostgreSQL only (`HistoryManager(broker=None)`), takes the last `--bars`
candles of each slice and writes one self-contained HTML with a JSON payload
inside. No server, no CDN: the page opens offline.

Rules are fixed at build time and shown in the page footer: a body extremum is
confirmed by `--window` bars on each side plus a move threshold, and a level
ends at the first decisive crossing (see `src/visualization/situation.py`).
Thresholds default to 0.8/0.1 on 1h, 1.5/0.3 on 4h, 2.5/0.5 on 1d.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.models import Candle  # noqa: E402
from src.market_data.preparation import prepare_candles  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402
from src.visualization.adaptive_ma import ema  # noqa: E402
from src.visualization.doji import Doji, find_doji  # noqa: E402
from src.visualization.patterns import (  # noqa: E402
    Pattern,
    find_patterns,
    split_non_trading,
)
from src.visualization.situation import (  # noqa: E402
    MINOR,
    BodyExtremum,
    MergedLevel,
    build_levels,
    find_body_extrema,
    merge_levels,
    restore_extrema,
    restore_levels,
    summarize,
    trading_candles,
)
from src.visualization.trade_plan import (  # noqa: E402
    DEFAULT_MAX_BARS,
    DEFAULT_SL_PAD_BPS,
    TradePlan,
    plan_trades,
    summarize_trades,
)

# Consolidation zones are switched off (ADR-046): the code stays for a possible
# return, the page and the payload no longer carry them.
# from src.visualization.zones import ConsolidationZone, select_zones  # noqa: E402

logger = logging.getLogger("situation")

TEMPLATE_PATH = ROOT / "src" / "visualization" / "situation_template.html"
INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
DEFAULT_OUT = ROOT / "out" / "situation.html"
DEFAULT_TICKERS = ("MGNT", "T", "VTBR", "SBER", "GAZP")
DEFAULT_TFS = ("1h", "4h", "1d")
DEFAULT_BARS = 1300
#: Bars shown when the page opens. The rest of the history is loaded and
#: reachable by wheel zoom and drag; 300 keeps the first screen as before.
DEFAULT_VISIBLE = 300
DEFAULT_WINDOW = 15
#: Near levels of one kind are merged into a single line when the band
#: (max - min) / mean stays inside this percent. 0 disables merging.
#: 0.25 was too tight: VTBR 1h lows 56.57 / 56.77 sit 0.35% apart and read as
#: one support. At 0.4 the 15 default slices gain five merges, all same-kind
#: pairs 0.29-0.40% apart.
DEFAULT_MERGE_PCT = 0.4
#: Merged points must also be close in time: a point further than this many bars
#: from the group's first point starts a new line. Price alone merged touches a
#: year apart — GAZP 1d 30.08.2024 (130.89) and 18.12.2025 (130.53) became one
#: line, 462 bars long and crossed 51 times.
DEFAULT_MERGE_SPAN_BARS = 150
#: (move threshold, break threshold) in percent, per timeframe — major scale.
DEFAULT_THRESHOLDS = {"1h": (0.8, 0.1), "4h": (1.5, 0.3), "1d": (2.5, 0.5)}
#: Fallback for a timeframe without its own entry.
FALLBACK_THRESHOLDS = (1.5, 0.1)
#: Minor scale: a narrower window sees smaller turns, so its depth threshold is
#: lower (~40% of the major one) and its extrema are drawn as dots without lines.
MINOR_WINDOW = 5
DEFAULT_MINOR_THRESHOLDS = {"1h": 0.4, "4h": 0.6, "1d": 1.2}
FALLBACK_MINOR_THRESHOLD = 0.6
#: EMA periods drawn on the chart, toggleable in the page.
EMA_PERIODS = (100, 150, 200)
# Consolidation zones are switched off (ADR-046); constants kept with the code.
#: Consolidation zones (ADR-043). A band of one kind tested from both sides.
# ZONE_MAX_WIDTH = 7.0
# ZONE_MIN_BARS = 12
# ZONE_MIN_TOUCHES = 3
# ZONE_BALANCE = 0.4
# ZONE_TOUCH_PCT = 0.3
# ZONE_MAX_GAP = 60
#: Doji: body as a share of the bar range (ADR-044). 0.10 is the classic
#: threshold; on 1300 bars it leaves 2-8 doji per slice among the extrema.
DEFAULT_DOJI_RATIO = 0.1


def load_figi(path: Path) -> dict[str, str]:
    """ticker -> figi from config/instruments.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["ticker"].upper(): item["figi"] for item in data.get("instruments", [])}


def parse_list(value: str) -> list[str]:
    parts = [part.strip().upper() for part in value.split(",") if part.strip()]
    if not parts:
        raise SystemExit("empty list")
    return parts


def parse_timeframes(value: str) -> list[str]:
    valid = [timeframe.value for timeframe in Timeframe]
    parts = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [part for part in parts if part not in valid]
    if unknown:
        raise SystemExit(f"unknown timeframe(s): {', '.join(unknown)}; use {', '.join(valid)}")
    ordered: list[str] = []
    for part in parts:
        if part not in ordered:
            ordered.append(part)
    return ordered


def parse_thresholds(value: str | None) -> dict[str, tuple[float, float]]:
    """`TF=MOVE:BREAK,...` merged over the defaults."""
    thresholds = dict(DEFAULT_THRESHOLDS)
    if value is None:
        return thresholds
    for chunk in value.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        timeframe, _, rest = chunk.partition("=")
        move_raw, _, break_raw = rest.partition(":")
        try:
            move, brk = float(move_raw), float(break_raw)
        except ValueError as exc:
            raise SystemExit(
                f"bad --thresholds entry {chunk!r}, expected TF=MOVE:BREAK, e.g. 4h=1.5:0.3"
            ) from exc
        if move < 0 or brk < 0:
            raise SystemExit(f"thresholds must be >= 0, got {chunk!r}")
        thresholds[timeframe.strip()] = (move, brk)
    return thresholds


def parse_minor_thresholds(value: str | None) -> dict[str, float]:
    """`TF=PCT,...` merged over the minor-scale defaults."""
    thresholds = dict(DEFAULT_MINOR_THRESHOLDS)
    if value is None:
        return thresholds
    for chunk in value.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        timeframe, _, pct_raw = chunk.partition("=")
        try:
            pct = float(pct_raw)
        except ValueError as exc:
            raise SystemExit(
                f"bad --minor-thresholds entry {chunk!r}, expected TF=PCT, e.g. 4h=0.6"
            ) from exc
        if pct < 0:
            raise SystemExit(f"minor thresholds must be >= 0, got {chunk!r}")
        thresholds[timeframe.strip()] = pct
    return thresholds


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Current-situation snapshot: body extrema and levels, one HTML"
    )
    parser.add_argument(
        "--tickers", default=",".join(DEFAULT_TICKERS), help="comma-separated tickers"
    )
    parser.add_argument(
        "--tf", default=",".join(DEFAULT_TFS), help="comma-separated timeframes"
    )
    parser.add_argument(
        "--bars", type=int, default=DEFAULT_BARS, help=f"bars per slice (default {DEFAULT_BARS})"
    )
    parser.add_argument(
        "--visible",
        type=int,
        default=DEFAULT_VISIBLE,
        metavar="N",
        help=(
            "bars shown when the page opens; 0 shows the whole history. The rest is "
            f"reachable by zoom and drag (default {DEFAULT_VISIBLE})"
        ),
    )
    parser.add_argument(
        "--window",
        type=int,
        default=DEFAULT_WINDOW,
        help=f"bars on each side that must stay below/above the extremum body (default {DEFAULT_WINDOW})",
    )
    parser.add_argument(
        "--thresholds",
        default=None,
        metavar="TF=MOVE:BREAK,...",
        help=(
            "override per-timeframe thresholds in percent, e.g. 1h=0.8:0.1,4h=1.5:0.3 "
            "(defaults: 1h 0.8/0.1, 4h 1.5/0.3, 1d 2.5/0.5)"
        ),
    )
    parser.add_argument(
        "--minor-thresholds",
        default=None,
        metavar="TF=PCT,...",
        help=(
            f"minor-scale depth thresholds (window {MINOR_WINDOW}, dots without lines), "
            "e.g. 1h=0.4,4h=0.6,1d=1.2 "
            f"(defaults: {','.join(f'{tf}={pct:g}' for tf, pct in DEFAULT_MINOR_THRESHOLDS.items())})"
        ),
    )
    parser.add_argument(
        "--merge-pct",
        type=float,
        default=DEFAULT_MERGE_PCT,
        metavar="PCT",
        help=(
            "merge same-kind levels whose price band (max-min)/mean is within PCT "
            f"percent into one line at the average price; 0 disables (default {DEFAULT_MERGE_PCT:g})"
        ),
    )
    parser.add_argument(
        "--merge-span-bars",
        type=int,
        default=DEFAULT_MERGE_SPAN_BARS,
        metavar="N",
        help=(
            "a merged line may span at most N bars from its first point; a further "
            f"touch starts a new line (default {DEFAULT_MERGE_SPAN_BARS})"
        ),
    )
    parser.add_argument(
        "--no-minor", action="store_true", help="skip the minor-scale extrema entirely"
    )
    # Zones are switched off (ADR-046); the flag stays with the code.
    # parser.add_argument(
    #     "--no-zones",
    #     action="store_true",
    #     help="skip consolidation zones; the page hides the zones tab, toggle and layer",
    # )
    parser.add_argument(
        "--doji-ratio",
        type=float,
        default=DEFAULT_DOJI_RATIO,
        metavar="RATIO",
        help=(
            "a doji is an extremum bar whose body is at most RATIO of its range; "
            f"0 disables (default {DEFAULT_DOJI_RATIO:g})"
        ),
    )
    parser.add_argument(
        "--no-patterns",
        action="store_true",
        help="skip candlestick patterns; the page hides the toggle, legend and counter",
    )
    parser.add_argument(
        "--no-pattern-holidays",
        action="store_true",
        help=(
            "keep patterns that touch a weekend or a non-trading (holiday) bar; "
            "by default such formations are dropped"
        ),
    )
    parser.add_argument(
        "--sl-pad-bps",
        type=float,
        default=DEFAULT_SL_PAD_BPS,
        metavar="BPS",
        help=(
            "test TP/SL: stop is placed BPS beyond the pattern extreme, in bps "
            f"(default {DEFAULT_SL_PAD_BPS:g})"
        ),
    )
    parser.add_argument(
        "--trade-bars",
        type=int,
        default=DEFAULT_MAX_BARS,
        metavar="N",
        help=(
            "test TP/SL: bars after the entry a trade may stay open, a display limit; "
            f"unfinished trades are marked open (default {DEFAULT_MAX_BARS})"
        ),
    )
    parser.add_argument(
        "--no-trades",
        action="store_true",
        help="skip the test TP/SL layer; the page hides the toggle, tab and win rate",
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--open", action="store_true", help="open the file in a browser")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def serialize_bars(candles: list[Candle]) -> list[list[float]]:
    """[epoch_ms, open, high, low, close, volume] — the page's wire format."""
    return [
        [
            int(candle.open_time.timestamp() * 1000),
            candle.open,
            candle.high,
            candle.low,
            candle.close,
            candle.volume,
        ]
        for candle in candles
    ]


def serialize_levels(levels: list[MergedLevel]) -> list[dict]:
    """One line per merged level; `pts` keeps the extrema behind it."""
    return [
        {
            "i": level.start_index,
            "t": int(level.start_time.timestamp() * 1000),
            "p": round(level.price, 2),
            "kind": level.kind,
            "n": len(level.members),
            "pts": [
                {"i": item.index, "t": int(item.time.timestamp() * 1000), "p": item.price}
                for item in level.members
            ],
            "breakI": level.break_index,
            "breakT": int(level.break_time.timestamp() * 1000) if level.break_time else None,
            "breakP": level.break_price,
            "dir": level.break_direction,
        }
        for level in levels
    ]


def serialize_emas(candles: list[Candle]) -> dict[str, dict]:
    """period -> {o: first drawn index, v: values from that index}.

    Storing the offset instead of a `null` warmup keeps the payload small: 300
    bars give 101 points for EMA 200, not 300 entries with 199 nulls.
    """
    closes = [candle.close for candle in candles]
    payload: dict[str, dict] = {}
    for period in EMA_PERIODS:
        line = ema(closes, period)
        start = next((index for index, value in enumerate(line) if value is not None), None)
        if start is None:
            continue
        payload[str(period)] = {
            "o": start,
            "v": [round(value, 4) for value in line[start:] if value is not None],
        }
    return payload


# Zones are switched off (ADR-046); `serialize_zones()` is kept with the code.
# def serialize_zones(zones: list[ConsolidationZone]) -> list[dict]:
#     """One band per zone; the page draws it as a rectangle."""
#     return [
#         {
#             "s": zone.start,
#             "e": zone.end,
#             "t": zone.top,
#             "b": zone.bottom,
#             "w": round(zone.width_pct, 2),
#             "bars": zone.bars,
#             "tt": zone.touches_top,
#             "tb": zone.touches_bottom,
#             "brk": zone.broken,
#             "brkT": int(zone.break_time.timestamp() * 1000) if zone.break_time else None,
#         }
#         for zone in zones
#     ]


def serialize_doji(items: list[Doji]) -> list[dict]:
    """One marker per doji; the page draws a triangle at the bar's extreme."""
    return [
        {
            "i": item.index,
            "t": int(item.time.timestamp() * 1000),
            "kind": item.kind,
            "r": round(item.body_ratio, 3),
            "scale": item.scale,
        }
        for item in items
    ]


def serialize_patterns(items: list[Pattern]) -> list[dict]:
    """One formation per entry; `i` lists every bar it spans, oldest first."""
    return [
        {"n": item.name, "d": item.direction, "i": list(item.indexes)} for item in items
    ]


def serialize_trades(plans: list[TradePlan]) -> list[dict]:
    """Test TP/SL per formation: levels, the exit found and its result."""
    return [plan.describe() for plan in plans]


def build_slice(
    candles: list[Candle],
    *,
    window: int,
    move_pct: float,
    break_pct: float,
    minor_pct: float | None = None,
    merge_pct: float = DEFAULT_MERGE_PCT,
    merge_span_bars: int = DEFAULT_MERGE_SPAN_BARS,
    doji_ratio: float = DEFAULT_DOJI_RATIO,
    patterns_enabled: bool = True,
    pattern_holidays: bool = True,
    timeframe: str = "1h",
    trades_enabled: bool = True,
    sl_pad_bps: float = DEFAULT_SL_PAD_BPS,
    trade_bars: int = DEFAULT_MAX_BARS,
) -> dict:
    """One timeframe: major extrema with lines, minor extrema as dots only.

    Extrema, levels and crossings are built on the trading series only: a
    weekend or flat auction bar is neither an extremum nor a neighbour nor a
    crossing (ADR-051). Indexes are restored to the drawn series afterwards.
    """
    trading, index_map = trading_candles(candles)
    raw_extrema = find_body_extrema(trading, window=window, min_move_pct=move_pct)
    extrema = restore_extrema(raw_extrema, index_map)
    raw = build_levels(trading, raw_extrema, break_pct=break_pct)
    levels = restore_levels(
        merge_levels(
            trading,
            raw,
            tolerance_pct=merge_pct,
            break_pct=break_pct,
            max_span_bars=merge_span_bars,
        ),
        index_map,
    )
    summary = summarize(levels)
    summary["bars"] = len(candles)
    summary["anomalous"] = len(candles) - len(trading)

    minor: list[BodyExtremum] = []
    if minor_pct is not None:
        minor = restore_extrema(
            find_body_extrema(
                trading,
                window=MINOR_WINDOW,
                min_move_pct=minor_pct,
                scale=MINOR,
            ),
            index_map,
        )
    summary["minor"] = len(minor)

    # Zones are switched off (ADR-046).
    # zones = (
    #     select_zones(
    #         candles,
    #         extrema + minor,
    #         break_pct=break_pct,
    #         max_width_pct=ZONE_MAX_WIDTH,
    #         min_bars=ZONE_MIN_BARS,
    #         min_touches=ZONE_MIN_TOUCHES,
    #         balance=ZONE_BALANCE,
    #         touch_pct=ZONE_TOUCH_PCT,
    #         max_gap=ZONE_MAX_GAP,
    #     )
    #     if zones_enabled
    #     else []
    # )
    # summary["zones"] = len(zones)
    # summary["zones_alive"] = sum(1 for zone in zones if zone.alive)

    doji = (
        find_doji(candles, extrema + minor, max_body_ratio=doji_ratio)
        if doji_ratio > 0
        else []
    )
    summary["doji"] = len(doji)

    patterns = find_patterns(candles) if patterns_enabled else []
    skipped = 0
    if patterns and pattern_holidays:
        patterns, dropped = split_non_trading(patterns, candles)
        skipped = len(dropped)
    summary.update(
        {
            "patterns": len(patterns),
            "pattern_bars": len({index for item in patterns for index in item.indexes}),
            "patterns_bull": sum(1 for item in patterns if item.direction == "bull"),
            "patterns_bear": sum(1 for item in patterns if item.direction == "bear"),
            "patterns_non_trading": skipped,
        }
    )

    # Test TP/SL for every formation: entry on the next open, stop beyond the
    # pattern, take profit as a multiple of the risk (ADR-047).
    plans = (
        plan_trades(
            candles,
            patterns,
            timeframe=timeframe,
            sl_pad_bps=sl_pad_bps,
            max_bars=trade_bars,
        )
        if trades_enabled and patterns
        else []
    )
    summary.update(summarize_trades(plans))

    def dump(items: list[BodyExtremum]) -> list[dict]:
        return [
            {
                "i": item.index,
                "t": int(item.time.timestamp() * 1000),
                "p": item.price,
                "kind": item.kind,
            }
            for item in items
        ]

    return {
        "bars": serialize_bars(candles),
        "extrema": dump(extrema),
        "minor": dump(minor),
        "levels": serialize_levels(levels),
        # "zones": serialize_zones(zones),  # switched off, ADR-046
        "doji": serialize_doji(doji),
        "patterns": serialize_patterns(patterns),
        "trades": serialize_trades(plans),
        "ema": serialize_emas(candles),
        "summary": summary,
    }


def params_line(
    thresholds: dict[str, tuple[float, float]],
    minor: dict[str, float],
    window: int,
    bars: int,
    visible: int,
    minor_enabled: bool,
    merge_pct: float,
    doji_ratio: float,
    trades_enabled: bool = True,
    sl_pad_bps: float = DEFAULT_SL_PAD_BPS,
    trade_bars: int = DEFAULT_MAX_BARS,
    merge_span_bars: int = DEFAULT_MERGE_SPAN_BARS,
) -> str:
    parts = [
        f"{tf} {thresholds.get(tf, FALLBACK_THRESHOLDS)[0]:g}%/{thresholds.get(tf, FALLBACK_THRESHOLDS)[1]:g}%"
        for tf in DEFAULT_TFS
    ]
    line = f"окно {window} · {bars} свечей, показано {min(visible, bars)} · ход/пробой: " + " · ".join(parts)
    if merge_pct > 0:
        line += f" · склейка ±{merge_pct:g}% по средней, не дальше {merge_span_bars} баров"
    if doji_ratio > 0:
        line += f" · дожи: тело ≤ {doji_ratio * 100:g}% диапазона"
    if minor_enabled:
        minor_parts = [
            f"{tf} {minor.get(tf, FALLBACK_MINOR_THRESHOLD):g}%" for tf in DEFAULT_TFS
        ]
        line += f" · мелкие: окно {MINOR_WINDOW} · " + " · ".join(minor_parts)
    if trades_enabled:
        line += (
            f" · тестовые TP/SL: SL за экстремумом +{sl_pad_bps:g} bps, "
            "TP ×2/×3/×4 риска (1h/4h/1d), до "
            f"{trade_bars} баров, дальше «открыта»"
        )
    return line


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    load_dotenv(ROOT / ".env")

    tickers = parse_list(args.tickers)
    timeframes = parse_timeframes(args.tf)
    thresholds = parse_thresholds(args.thresholds)
    minor_thresholds = parse_minor_thresholds(args.minor_thresholds)

    figi = load_figi(INSTRUMENTS_PATH)
    missing = [ticker for ticker in tickers if ticker not in figi]
    if missing:
        raise SystemExit(f"tickers missing from config/instruments.json: {', '.join(missing)}")

    history = HistoryManager(broker=None)  # type: ignore[arg-type]
    payload_tickers: dict[str, dict[str, dict]] = {}
    for ticker in tickers:
        by_tf: dict[str, dict] = {}
        for timeframe in timeframes:
            candles = prepare_candles(
                history.get_candles(figi[ticker], Timeframe(timeframe)), min_bars=1
            )[-args.bars :]
            move_pct, break_pct = thresholds.get(timeframe, FALLBACK_THRESHOLDS)
            minor_pct = (
                None
                if args.no_minor
                else minor_thresholds.get(timeframe, FALLBACK_MINOR_THRESHOLD)
            )
            data = build_slice(
                candles,
                window=args.window,
                move_pct=move_pct,
                break_pct=break_pct,
                minor_pct=minor_pct,
                merge_pct=args.merge_pct,
                merge_span_bars=args.merge_span_bars,
                doji_ratio=args.doji_ratio,
                patterns_enabled=not args.no_patterns,
                pattern_holidays=not args.no_pattern_holidays,
                timeframe=timeframe,
                trades_enabled=not args.no_trades,
                sl_pad_bps=args.sl_pad_bps,
                trade_bars=args.trade_bars,
            )
            by_tf[timeframe] = data
            summary = data["summary"]
            if candles:
                logger.info(
                    "%s %s: %d bars, %d lines from %d extrema (%d alive), %d minor, "
                    "%d doji, %d patterns on %d bars (%d on non-trading bars dropped), "
                    "%d trades, win rate %.1f%% on %d closed",
                    ticker,
                    timeframe,
                    len(candles),
                    summary["levels"],
                    summary["points"],
                    summary["alive"],
                    summary["minor"],
                    summary["doji"],
                    summary["patterns"],
                    summary["pattern_bars"],
                    summary["patterns_non_trading"],
                    summary["trades"],
                    summary["win_rate"],
                    summary["closed"],
                )
            else:
                logger.warning("%s %s: no candles in market_data", ticker, timeframe)
        payload_tickers[ticker] = by_tf

    payload_visible = args.visible if args.visible > 0 else args.bars
    payload_visible = min(payload_visible, args.bars)
    payload = {
        "order": {"tickers": tickers, "timeframes": timeframes},
        "meta": {
            "visible": payload_visible,
            # "zones": not args.no_zones,  # switched off, ADR-046
            "doji": args.doji_ratio > 0,
            "patterns": not args.no_patterns,
            "patternHolidays": not args.no_pattern_holidays,
            "trades": not args.no_trades,
            "params": params_line(
                thresholds,
                minor_thresholds,
                args.window,
                args.bars,
                payload_visible,
                not args.no_minor,
                args.merge_pct,
                args.doji_ratio,
                trades_enabled=not args.no_trades,
                sl_pad_bps=args.sl_pad_bps,
                trade_bars=args.trade_bars,
                merge_span_bars=args.merge_span_bars,
            )
        },
        "tickers": payload_tickers,
    }
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    html = template.replace(
        "/*__DATA__*/",
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
    )
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    print(target)
    if args.open:
        webbrowser.open(target.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
