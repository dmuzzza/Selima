"""Page of the Trends Levels strategy: candles and body extrema only (ADR-064).

    uv run python -m src.strategies.trends_levels.page
    uv run python -m src.strategies.trends_levels.page --tickers MGNT,GAZP --tf 4h --bars 800
    uv run python -m src.strategies.trends_levels.page --no-data

One command reads the candles from PostgreSQL, builds the payload with the
numbers of `config/trends_levels.json` and writes the page next to the strategy:
`trends_levels_data.json` and `trends_levels.html` (both git-ignored).

The extrema come from `find_causal_extrema`: every extremum carries the bar
that confirms it (`member + window`), the same function the strategy reads, so
the page cannot show a turning point earlier than the strategy may use it.
Trend lines and their dashed extensions come from `lines.py` (ADR-065).
Horizontal levels and zones are back as geometry only (ADR-066): the causal
builder of `level_breakout` (`build_causal_structure`) draws them, there are no
trades, no report and no filters on the page.
"""

from __future__ import annotations

import argparse
import json
import logging
import webbrowser
from collections.abc import Sequence
from pathlib import Path

from dotenv import load_dotenv

from src.backtest.level_breakout import LevelRules, build_causal_structure
from src.market_data.models import Candle
from src.market_data.timeframe import Timeframe
from src.visualization.level_breakout_payload import serialize_levels, serialize_zones
from src.visualization.situation import MINOR, trading_candles
from src.visualization.swings import HIGH, LOW

from .config import get_default_config
from .extrema import CausalExtremum, find_causal_extrema, without_weekend
from .lines import LineExtension, TrendLine, build_trend_lines, merge_extensions

logger = logging.getLogger("trends_levels_page")

ROOT = Path(__file__).resolve().parents[3]
PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = PACKAGE_DIR / "page_template.html"
DATA_PATH = PACKAGE_DIR / "trends_levels_data.json"
OUT_PATH = PACKAGE_DIR / "trends_levels.html"
INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"

PLACEHOLDER = "/*__DATA__*/ null"
REQUIRED_KEYS = ("order", "meta", "tickers")
DEFAULT_TICKERS = ("MGNT", "T", "VTBR", "GAZP", "AFLT", "PLZL")
DEFAULT_TIMEFRAMES = ("1h", "4h", "1d")
DEFAULT_BARS = 1300
DEFAULT_VISIBLE = 300


def _ms(candle: Candle) -> int:
    return int(candle.open_time.timestamp() * 1000)


def serialize_bars(candles: Sequence[Candle]) -> list[list[float]]:
    """[epoch_ms, open, high, low, close, volume] — the page's wire format."""
    return [
        [_ms(candle), candle.open, candle.high, candle.low, candle.close, candle.volume]
        for candle in candles
    ]


def serialize_extrema(extrema: Sequence[CausalExtremum]) -> list[dict]:
    """One point per extremum with the bar that confirms it (ADR-064)."""
    return [
        {
            "i": item.index,
            "t": int(item.time.timestamp() * 1000),
            "p": round(item.price, 2),
            "kind": item.kind,
            "confirm": item.confirmed_index,
        }
        for item in extrema
    ]


def serialize_lines(lines: Sequence[TrendLine]) -> list[list[float | int | str]]:
    """Trend lines in a compact wire format (ADR-065).

    `[first_index, second_index, first_price, second_price, confirmed_index,
    angle_deg, kind, end_index]` — the page takes the times from the bars by
    index. The page draws only the solid pair; the dashed continuation is one
    per second point and comes from `serialize_extensions` (ADR-065).
    """
    return [
        [
            line.first.index,
            line.second.index,
            round(line.first.price, 2),
            round(line.second.price, 2),
            line.confirmed_index,
            round(line.angle_deg, 1),
            line.kind,
            line.end_index,
        ]
        for line in lines
    ]


def serialize_extensions(
    extensions: Sequence[LineExtension],
) -> list[list[float | int | str]]:
    """Dashed extensions in a compact wire format (ADR-065).

    `[second_index, second_price, slope_price_per_bar, angle_deg, kind,
    end_index, sources]` — one extension per second extremum, the mean of its
    pairs; the page clips `end_index` at the right edge of the view.
    """
    return [
        [
            item.second.index,
            round(item.second.price, 2),
            round(item.slope_price_per_bar, 6),
            round(item.angle_deg, 1),
            item.kind,
            item.end_index,
            item.sources,
        ]
        for item in extensions
    ]


def summarize(
    extrema: Sequence[CausalExtremum],
    minor: Sequence[CausalExtremum],
    lines: Sequence[TrendLine],
    extensions: Sequence[LineExtension],
    levels: Sequence[dict],
    zones: Sequence[dict],
    bars: int,
    anomalous: int,
    weekend: int,
    config: dict,
) -> dict:
    return {
        "bars": bars,
        "extrema": len(extrema),
        "highs": sum(1 for item in extrema if item.kind == HIGH),
        "lows": sum(1 for item in extrema if item.kind == LOW),
        "minor": len(minor),
        "lines": len(lines),
        "lines_broken": sum(1 for line in lines if line.broken),
        "extensions": len(extensions),
        "extensions_broken": sum(1 for item in extensions if item.broken),
        "levels": len(levels),
        "levels_alive": sum(1 for item in levels if item["breakI"] is None),
        "levels_broken": sum(1 for item in levels if item["breakI"] is not None),
        "zones": len(zones),
        "anomalous": anomalous,
        "weekend": weekend,
        "window": int(config["window"]),
        "min_move_pct": float(config["min_move_pct"]),
        "minor_window": int(config["minor_window"]),
        "minor_min_move_pct": float(config["minor_min_move_pct"]),
        "line_min_angle_deg": float(config["line_min_angle_deg"]),
        "line_max_angle_deg": float(config["line_max_angle_deg"]),
        "line_angle_scale_pct_per_bar": float(config["line_angle_scale_pct_per_bar"]),
        "level_break_pct": float(config["level_break_pct"]),
        "level_merge_tolerance_pct": float(config["level_merge_tolerance_pct"]),
        "level_max_span_bars": int(config["level_max_span_bars"]),
    }


def build_slice(candles: Sequence[Candle], *, timeframe: str) -> dict:
    """One timeframe of the payload: bars and the extrema of the model.

    Weekend bars are dropped before anything else: they are not drawn and no
    window counts them (ADR-064). Indexes of the slice are the indexes of the
    kept series.
    """
    config = get_default_config(timeframe)
    total = len(candles)
    if config["exclude_weekend"]:
        candles, _ = without_weekend(candles)
    dropped = total - len(candles)
    window = int(config["window"])
    extrema = find_causal_extrema(
        candles,
        window=window,
        min_move_pct=float(config["min_move_pct"]),
    )
    minor = find_causal_extrema(
        candles,
        window=int(config["minor_window"]),
        min_move_pct=float(config["minor_min_move_pct"]),
        scale=MINOR,
    )
    # Trend lines are built from the major extrema only: the minor picture is
    # not part of the model (ADR-065).
    lines = build_trend_lines(
        extrema,
        candles,
        min_angle_deg=float(config["line_min_angle_deg"]),
        max_angle_deg=float(config["line_max_angle_deg"]),
        scale_pct_per_bar=float(config["line_angle_scale_pct_per_bar"]),
    )
    extensions = merge_extensions(
        lines,
        candles,
        min_angle_deg=float(config["line_min_angle_deg"]),
        max_angle_deg=float(config["line_max_angle_deg"]),
        scale_pct_per_bar=float(config["line_angle_scale_pct_per_bar"]),
    )
    # Horizontal levels and zones: the causal builder of level_breakout on the
    # same series (ADR-054, ADR-057, ADR-059, ADR-066). Geometry only.
    rules = LevelRules(
        window=window,
        min_move_pct=float(config["min_move_pct"]),
        break_pct=float(config["level_break_pct"]),
        merge_tolerance_pct=float(config["level_merge_tolerance_pct"]),
        max_span_bars=int(config["level_max_span_bars"]),
    )
    raw_levels, raw_zones = build_causal_structure(candles, rules)
    levels = serialize_levels(raw_levels, candles)
    zones = serialize_zones(raw_zones, candles)
    trading, _ = trading_candles(candles)
    return {
        "bars": serialize_bars(candles),
        "extrema": serialize_extrema(extrema),
        "minor": serialize_extrema(minor),
        "lines": serialize_lines(lines),
        "extensions": serialize_extensions(extensions),
        "levels": levels,
        "zones": zones,
        "summary": summarize(
            extrema,
            minor,
            lines,
            extensions,
            levels,
            zones,
            len(candles),
            len(candles) - len(trading),
            dropped,
            config,
        ),
    }


def load_payload(path: Path) -> str:
    """Read and validate the payload; returns its exact text for substitution."""
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise SystemExit(f"{path}: invalid JSON — {error}") from error
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: payload must be a JSON object")
    missing = [key for key in REQUIRED_KEYS if key not in data]
    if missing:
        raise SystemExit(f"{path}: missing payload keys: {', '.join(missing)}")
    return text


def build(template: Path, payload: Path) -> str:
    """Template text with the payload substituted into the `__DATA__` placeholder."""
    page = template.read_text(encoding="utf-8")
    if PLACEHOLDER not in page:
        raise SystemExit(f"{template}: placeholder {PLACEHOLDER} not found")
    return page.replace(PLACEHOLDER, load_payload(payload), 1)


def load_figi(path: Path) -> dict[str, str]:
    """ticker -> figi from config/instruments.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["ticker"].upper(): item["figi"] for item in data.get("instruments", [])}


def parse_list(value: str) -> list[str]:
    parts = [part.strip().upper() for part in value.split(",") if part.strip()]
    if not parts:
        raise SystemExit("empty ticker list")
    return parts


def parse_timeframes(value: str) -> list[str]:
    valid = [timeframe.value for timeframe in Timeframe]
    parts = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [part for part in parts if part not in valid]
    if unknown:
        raise SystemExit(f"unknown timeframe(s): {', '.join(unknown)}; valid: {', '.join(valid)}")
    return parts


def build_payload(
    tickers: list[str],
    timeframes: list[str],
    *,
    bars: int = DEFAULT_BARS,
    visible: int = DEFAULT_VISIBLE,
) -> dict:
    """Read the candles and build the whole payload of the page."""
    # The database is only needed when the candles are read: `--no-data`
    # rebuilds the page from the saved payload without importing the driver.
    from src.market_data.history_manager import HistoryManager
    from src.market_data.preparation import prepare_candles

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
            )
            data = build_slice(candles[-bars:], timeframe=timeframe)
            by_tf[timeframe] = data
            summary = data["summary"]
            logger.info(
                "%s %s: %d bars, %d extrema (%d highs, %d lows), %d minor, "
                "%d lines, %d extensions (%d broken), %d levels (%d alive), "
                "%d zones, %d anomalous",
                ticker,
                timeframe,
                summary["bars"],
                summary["extrema"],
                summary["highs"],
                summary["lows"],
                summary["minor"],
                summary["lines"],
                summary["extensions"],
                summary["extensions_broken"],
                summary["levels"],
                summary["levels_alive"],
                summary["zones"],
                summary["anomalous"],
            )
        payload_tickers[ticker] = by_tf

    # The page shows `visible` bars of a slice: never more than the slice holds.
    return {
        "order": {"tickers": tickers, "timeframes": timeframes},
        "meta": {"visible": visible if visible < bars else bars},
        "tickers": payload_tickers,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the Trends Levels page: candles from PostgreSQL, "
        "causal body extrema of config/trends_levels.json, page payload."
    )
    parser.add_argument(
        "--tickers", default=",".join(DEFAULT_TICKERS), help="comma-separated tickers"
    )
    parser.add_argument(
        "--tf", default=",".join(DEFAULT_TIMEFRAMES), help="comma-separated timeframes"
    )
    parser.add_argument("--bars", type=int, default=DEFAULT_BARS, help="bars per slice")
    parser.add_argument("--visible", type=int, default=DEFAULT_VISIBLE, help="bars shown at once")
    parser.add_argument("--template", default=str(TEMPLATE_PATH), help="page template")
    parser.add_argument("--data", default=str(DATA_PATH), help="JSON payload")
    parser.add_argument("--out", default=str(OUT_PATH), help="output HTML page")
    parser.add_argument(
        "--no-data",
        action="store_true",
        help="skip the database: rebuild the page from the saved payload",
    )
    parser.add_argument("--open", action="store_true", help="open the page in a browser")
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    template = Path(args.template)
    payload = Path(args.data)
    out = Path(args.out)

    if not args.no_data:
        load_dotenv(ROOT / ".env")
        data = build_payload(
            parse_list(args.tickers),
            parse_timeframes(args.tf),
            bars=args.bars,
            visible=args.visible,
        )
        payload.parent.mkdir(parents=True, exist_ok=True)
        payload.write_text(
            json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
            newline="",
        )
        logger.info("saved %s (%d bytes)", payload, payload.stat().st_size)

    page = build(template, payload)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", newline="")
    print(
        f"saved {out} ({len(page.encode('utf-8'))} bytes) "
        f"from {template.name} + {payload.name}"
    )
    if args.open:
        webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
