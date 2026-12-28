"""HTML report of the Trends Levels signal study (ADR-067).

    uv run python -m src.strategies.trends_levels.report
    uv run python -m src.strategies.trends_levels.report --tickers SBER,VTBR --tf 4h --bars 1300
    uv run python -m src.strategies.trends_levels.report --no-data

Reads the candles from PostgreSQL, studies every signal of every slice
(`analysis.py`) and writes a standalone HTML page next to the strategy:
`trends_levels_report.html` plus the payload `trends_levels_report_data.json`
(both git-ignored). No CDN, no network: the page opens from disk.
"""

from __future__ import annotations

import argparse
import json
import logging
import webbrowser
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv

from src.market_data.models import Candle
from src.market_data.timeframe import Timeframe

from .analysis import HORIZONS, WINDOW_BARS, SeriesStudy, analyze_series, build_report_payload
from .config import get_default_config

logger = logging.getLogger("trends_levels_report")

ROOT = Path(__file__).resolve().parents[3]
PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = PACKAGE_DIR / "report_template.html"
DATA_PATH = PACKAGE_DIR / "trends_levels_report_data.json"
OUT_PATH = PACKAGE_DIR / "trends_levels_report.html"
INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"

PLACEHOLDER = "/*__DATA__*/ null"
DEFAULT_TICKERS = ("MGNT", "T", "VTBR", "GAZP", "AFLT", "PLZL")
DEFAULT_TIMEFRAMES = ("1h", "4h", "1d")
DEFAULT_BARS = 1300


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
        raise SystemExit(
            f"unknown timeframe(s): {', '.join(unknown)}; valid: {', '.join(valid)}"
        )
    if not parts:
        raise SystemExit("empty timeframe list")
    return parts


def study_slice(
    candles: Sequence[Candle], *, ticker: str, timeframe: str, config: dict | None = None
) -> SeriesStudy:
    """One slice study: the function is pure, so the report is testable offline."""
    cfg = config if config is not None else get_default_config(timeframe)
    return analyze_series(candles, ticker=ticker, timeframe=timeframe, config=cfg)


def load_series(
    tickers: Sequence[str],
    timeframes: Sequence[str],
    *,
    bars: int = DEFAULT_BARS,
) -> list[SeriesStudy]:
    """Read the candles from PostgreSQL and study every ticker/timeframe slice."""
    from src.market_data.history_manager import HistoryManager
    from src.market_data.preparation import prepare_candles

    figi = load_figi(INSTRUMENTS_PATH)
    missing = [ticker for ticker in tickers if ticker not in figi]
    if missing:
        raise SystemExit(f"tickers missing from config/instruments.json: {', '.join(missing)}")

    history = HistoryManager(broker=None)  # type: ignore[arg-type]
    series: list[SeriesStudy] = []
    for ticker in tickers:
        for timeframe in timeframes:
            raw = history.get_candles(figi[ticker], Timeframe(timeframe))
            candles = prepare_candles(raw, min_bars=1)[-bars:]
            study = study_slice(candles, ticker=ticker, timeframe=timeframe)
            series.append(study)
            summary = study.describe()
            logger.info(
                "%s %s: %d bars (%d weekend dropped), %d signals (%d studied, "
                "%d no entry bar, %d short window), %d extensions broken",
                ticker,
                timeframe,
                summary["bars"],
                summary["weekend_dropped"],
                summary["signals"],
                summary["studied"],
                summary["no_entry_bar"],
                summary["short_window"],
                summary["broken"],
            )
    return series


def build(template: Path, payload: Path) -> str:
    """Template text with the payload substituted into the `__DATA__` placeholder."""
    page = template.read_text(encoding="utf-8")
    if PLACEHOLDER not in page:
        raise SystemExit(f"{template}: placeholder {PLACEHOLDER} not found")
    return page.replace(PLACEHOLDER, payload.read_text(encoding="utf-8"), 1)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the Trends Levels signal report: direction after the entry, "
        "factors (volume, EMA100/200, MACD, RSI) and per-group tables."
    )
    parser.add_argument(
        "--tickers", default=",".join(DEFAULT_TICKERS), help="comma-separated tickers"
    )
    parser.add_argument(
        "--tf", default=",".join(DEFAULT_TIMEFRAMES), help="comma-separated timeframes"
    )
    parser.add_argument("--bars", type=int, default=DEFAULT_BARS, help="bars per slice")
    parser.add_argument("--template", default=str(TEMPLATE_PATH), help="report template")
    parser.add_argument("--data", default=str(DATA_PATH), help="JSON payload")
    parser.add_argument("--out", default=str(OUT_PATH), help="output HTML report")
    parser.add_argument(
        "--no-data",
        action="store_true",
        help="skip the database: rebuild the report from the saved payload",
    )
    parser.add_argument("--open", action="store_true", help="open the report in a browser")
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    template = Path(args.template)
    payload_path = Path(args.data)
    out = Path(args.out)

    if not args.no_data:
        load_dotenv(ROOT / ".env")
        tickers = parse_list(args.tickers)
        timeframes = parse_timeframes(args.tf)
        series = load_series(tickers, timeframes, bars=args.bars)
        payload = build_report_payload(
            series,
            generated_at=datetime.now(UTC).astimezone().isoformat(timespec="seconds"),
            bars=args.bars,
            window_bars=WINDOW_BARS,
            horizons=HORIZONS,
        )
        payload_path.parent.mkdir(parents=True, exist_ok=True)
        payload_path.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
            newline="",
        )
        logger.info("saved %s (%d bytes)", payload_path, payload_path.stat().st_size)

    page = build(template, payload_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", newline="")
    print(
        f"saved {out} ({len(page.encode('utf-8'))} bytes) "
        f"from {template.name} + {payload_path.name}"
    )
    if args.open:
        webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
