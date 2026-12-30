"""Page of the VPVR Levels strategy: candles, volume, extrema and causal POC (ADR-069).

    uv run python -m src.strategies.vpvr_levels.page
    uv run python -m src.strategies.vpvr_levels.page --tickers MGNT,GAZP --tf 4h --bars 800
    uv run python -m src.strategies.vpvr_levels.page --no-data

One command reads the candles from PostgreSQL, builds the payload with the
numbers of `config/vpvr_levels.json` and writes the page next to the strategy:
`vpvr_levels_data.json` and `vpvr_levels.html` (both git-ignored).

Weekend bars are dropped before anything else, the same filter the strategy
uses. The page draws candles, volume, causal body extrema (`find_causal_extrema`)
and the causal POC with its value area (`causal_poc`), plus the volume profile
of the last window on the right. The entry rule is not defined yet.
"""

from __future__ import annotations

import argparse
import json
import logging
import webbrowser
from collections.abc import Sequence
from pathlib import Path

from dotenv import load_dotenv

from src.market_data.models import Candle
from src.market_data.timeframe import Timeframe
from src.strategies.trends_levels.extrema import CausalExtremum, find_causal_extrema
from src.visualization.situation import MINOR
from src.visualization.swings import HIGH, LOW

from .config import get_default_config
from .poc import CausalPoc, causal_poc, last_profile, project_senior_poc
from .strategy import is_weekend_bar

logger = logging.getLogger("vpvr_levels_page")

ROOT = Path(__file__).resolve().parents[3]
PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = PACKAGE_DIR / "page_template.html"
DATA_PATH = PACKAGE_DIR / "vpvr_levels_data.json"
OUT_PATH = PACKAGE_DIR / "vpvr_levels.html"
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


def without_weekend(candles: Sequence[Candle]) -> tuple[list[Candle], int]:
    """The series without weekend bars and how many bars were dropped."""
    kept = [candle for candle in candles if not is_weekend_bar(candle)]
    return kept, len(candles) - len(kept)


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


def serialize_poc(levels: Sequence[CausalPoc]) -> list[dict]:
    """Causal POC and value area per bar (ADR-069)."""
    return [
        {"i": item.index, "poc": item.poc, "vah": item.vah, "val": item.val}
        for item in levels
    ]


def summarize(
    bars: int,
    weekend: int,
    extrema: Sequence[CausalExtremum],
    minor: Sequence[CausalExtremum],
    poc: Sequence[CausalPoc],
    config: dict,
    senior: Sequence[dict] = (),
) -> dict:
    return {
        "poc_senior_bars": len(senior),
        "poc_senior_timeframe": config.get("poc_senior_timeframe"),
        "poc_senior_window": int(config["poc_senior_window"]),
        "poc_senior_color": config.get("poc_senior_color"),
        "bars": bars,
        "weekend": weekend,
        "extrema": len(extrema),
        "highs": sum(1 for item in extrema if item.kind == HIGH),
        "lows": sum(1 for item in extrema if item.kind == LOW),
        "minor": len(minor),
        "window": int(config["window"]),
        "min_move_pct": float(config["min_move_pct"]),
        "minor_window": int(config["minor_window"]),
        "minor_min_move_pct": float(config["minor_min_move_pct"]),
        "profile_window_bars": int(config["profile_window_bars"]),
        "poc_bars": len(poc),
        "poc_window": int(config["poc_window"]),
        "poc_step_pct": float(config["poc_step_pct"]),
        "poc_value_area_pct": float(config["poc_value_area_pct"]),
    }


def build_slice(
    candles: Sequence[Candle],
    *,
    timeframe: str,
    senior_candles: Sequence[Candle] | None = None,
) -> dict:
    """One timeframe of the payload: bars, extrema and causal POC (ADR-069).

    Weekend bars are dropped before anything else: they are not drawn and no
    window counts them (ADR-064). The extrema come from the same causal rule as
    trends_levels (`find_causal_extrema`): every extremum carries the bar that
    confirms it, so the page cannot show a turning point earlier than the
    strategy may use it. The POC and the value area are built from the window
    that ends on the bar itself (`causal_poc`), so a level of bar `t` is known
    on its close; the right-side histogram is the profile of the last window.

    The senior POC (`poc_senior`) is projected causally: a junior bar sees the
    senior value only from the close of the senior bar that produced it.
    """
    config = get_default_config(timeframe)
    total = len(candles)
    if config["exclude_weekend"]:
        candles, _ = without_weekend(candles)
    dropped = total - len(candles)
    senior: list[dict] = []
    senior_tf = config.get("poc_senior_timeframe")
    if config["poc_senior_enabled"] and senior_tf and senior_candles:
        senior_series = list(senior_candles)
        if config["exclude_weekend"]:
            senior_series, _ = without_weekend(senior_series)
        senior_config = get_default_config(str(senior_tf))
        senior = project_senior_poc(
            candles,
            senior_series,
            junior_duration=Timeframe(timeframe).to_timedelta,
            senior_duration=Timeframe(str(senior_tf)).to_timedelta,
            window=int(config["poc_senior_window"]),
            step_pct=float(senior_config["poc_step_pct"]),
            smooth_bins=int(senior_config["poc_smooth_bins"]),
        )
    extrema = find_causal_extrema(
        candles,
        window=int(config["window"]),
        min_move_pct=float(config["min_move_pct"]),
    )
    minor = find_causal_extrema(
        candles,
        window=int(config["minor_window"]),
        min_move_pct=float(config["minor_min_move_pct"]),
        scale=MINOR,
    )
    poc = causal_poc(
        candles,
        window=int(config["poc_window"]),
        step_pct=float(config["poc_step_pct"]),
        value_area_pct=float(config["poc_value_area_pct"]),
        smooth_bins=int(config["poc_smooth_bins"]),
    )
    profile = last_profile(
        candles,
        window=int(config["poc_window"]),
        step_pct=float(config["poc_step_pct"]),
        smooth_bins=int(config["poc_smooth_bins"]),
    )
    return {
        "bars": serialize_bars(candles),
        "extrema": serialize_extrema(extrema),
        "minor": serialize_extrema(minor),
        "poc": serialize_poc(poc),
        "poc_senior": senior,
        "profile": profile,
        "summary": summarize(
            len(candles), dropped, extrema, minor, poc, config, senior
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
        senior_cache: dict[str, list[Candle]] = {}
        for timeframe in timeframes:
            candles = prepare_candles(
                history.get_candles(figi[ticker], Timeframe(timeframe)), min_bars=1
            )
            senior_tf = get_default_config(timeframe).get("poc_senior_timeframe")
            senior_candles: list[Candle] | None = None
            if senior_tf:
                if senior_tf not in senior_cache:
                    senior_cache[senior_tf] = prepare_candles(
                        history.get_candles(figi[ticker], Timeframe(str(senior_tf))),
                        min_bars=1,
                    )
                senior_candles = senior_cache[senior_tf]
            data = build_slice(
                candles[-bars:], timeframe=timeframe, senior_candles=senior_candles
            )
            by_tf[timeframe] = data
            summary = data["summary"]
            logger.info(
                "%s %s: %d bars, %d weekend dropped, %d extrema (%d highs, %d lows), "
                "%d minor, %d poc bars, %d senior poc changes",
                ticker,
                timeframe,
                summary["bars"],
                summary["weekend"],
                summary["extrema"],
                summary["highs"],
                summary["lows"],
                summary["minor"],
                summary["poc_bars"],
                summary["poc_senior_bars"],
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
        description="Build the VPVR Levels page: candles from PostgreSQL, "
        "an empty chart of config/vpvr_levels.json, page payload."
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
