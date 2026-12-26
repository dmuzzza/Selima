"""Build the level-breakout working page: PostgreSQL -> payload -> HTML.

    uv run python scripts/situation_levels.py
    uv run python scripts/situation_levels.py --tickers MGNT,GAZP --tf 4h --bars 800
    uv run python scripts/situation_levels.py --no-data   # rebuild from the saved payload

One command does the whole job: reads the candles from PostgreSQL, builds the
causal levels of the `level_breakout` strategy (`config/level_breakout.json`),
writes the payload (`out/situation_levels_data.json`, git-ignored) and stitches
it into the page template (`out/situation_levels.html`).

The page's JS still computes the trades it draws (`breakoutTrades`): the levels
are the strategy's, the trade model is the page's own.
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
from src.market_data.preparation import prepare_candles  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402
from src.visualization.level_breakout_payload import build_slice  # noqa: E402

logger = logging.getLogger("situation_levels")

TEMPLATE_PATH = ROOT / "src" / "visualization" / "situation_levels_template.html"
DATA_PATH = ROOT / "out" / "situation_levels_data.json"
OUT_PATH = ROOT / "out" / "situation_levels.html"
INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"

PLACEHOLDER = "/*__DATA__*/ null"
REQUIRED_KEYS = ("order", "meta", "tickers")
DEFAULT_TICKERS = ("MGNT", "T", "VTBR", "GAZP", "AFLT", "PLZL")
DEFAULT_TIMEFRAMES = ("1h", "4h", "1d")
DEFAULT_BARS = 1300
DEFAULT_VISIBLE = 300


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
            closes = [candle.close for candle in candles]
            data = build_slice(
                candles[-bars:],
                timeframe=timeframe,
                ema_closes=closes,
            )
            by_tf[timeframe] = data
            summary = data["summary"]
            logger.info(
                "%s %s: %d bars, %d levels (%d alive, %d points), %d minor, %d anomalous",
                ticker,
                timeframe,
                summary["bars"],
                summary["levels"],
                summary["alive"],
                summary["points"],
                summary["minor"],
                summary["anomalous"],
            )
        payload_tickers[ticker] = by_tf

    return {
        "order": {"tickers": tickers, "timeframes": timeframes},
        "meta": {"visible": min(visible, bars)},
        "tickers": payload_tickers,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build out/situation_levels.html: candles from PostgreSQL, "
        "causal levels of the level_breakout strategy, page payload."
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
