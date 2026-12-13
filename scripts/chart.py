"""Static candle chart from the `market_data` table, for building theories.

    uv run python scripts/chart.py --ticker SBER --tf 4h --from 2025-01-01
    uv run python scripts/chart.py --tickers SBER,GAZP,LKOH --strategy dual_ma_crossover_after_testing
    uv run python scripts/chart.py --ticker T --tf 1h,4h,1d --no-strategy --swings 3:3

Reads PostgreSQL only: `HistoryManager(broker=None)`, no token, no network. The
series is prepared by `prepare_candles()` before anything else, so the picture
shows exactly the bars the backtest sees (ADR-028). The strategy is run on the
full history for indicator warmup; `--from/--to/--max-bars` clip the display
window only.

`--swings LEFT:RIGHT` marks body-based swing highs and lows, thinned by a
zig-zag threshold per timeframe (`--swing-thresholds`, defaults in
`DEFAULT_SWING_THRESHOLDS`, ADR-041). A list of timeframes (`--tf 1h,4h,1d`)
produces one HTML file with a dropdown switcher instead of one file per
timeframe; that mode draws candles, volume and swings only.

`--weekend-style` picks how weekend bars are shown (black repaint by default),
`--price-grid` draws horizontal lines at round prices: `auto` chooses the step
from 1, 2, 5, 10, 20, 25, 50, 100, ... keeping at most 15 lines, a number sets
the step exactly (`--price-grid 1` = every whole ruble), `none` disables it.

Costs come from `config/costs.json` per ticker, the same model the reports use,
so the hover numbers are the report numbers.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import webbrowser
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.backtest.costs import load_costs  # noqa: E402
from src.backtest.dividends import (  # noqa: E402
    applied_ex_bars,
    load_dividend_thresholds,
    load_dividends,
    resolve_events,
)
from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.models import Candle  # noqa: E402
from src.market_data.preparation import prepare_candles  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402
from src.strategies.strategy_factory import StrategyFactory  # noqa: E402
from src.visualization.adaptive_ma import deadband_ma, sma  # noqa: E402
from src.visualization.candles_chart import (  # noqa: E402
    ChartSeries,
    LineOverlay,
    build_figure,
    build_multi_figure,
    summary_line,
    swing_markers,
    write_html,
)
from src.visualization.swings import find_swings  # noqa: E402

logger = logging.getLogger("chart")

INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
DIVIDENDS_PATH = ROOT / "config" / "dividends.json"
THRESHOLDS_PATH = ROOT / "config" / "validation.json"
COSTS_PATH = ROOT / "config" / "costs.json"
DEFAULT_OUT_DIR = ROOT / "out"
DEFAULT_STRATEGY = "dual_ma_crossover_after_testing"
#: Hard cap on the bars written into one file: 1000 bars is a readable window
#: (~6 months of 4h) and keeps the file small enough to open and draw on.
DEFAULT_MAX_BARS = 1000
#: Zig-zag threshold per timeframe, in percent of the previous swing price.
#: Smaller moves are noise on that timeframe and are not marked (ADR-041).
DEFAULT_SWING_THRESHOLDS = {"1h": 0.5, "4h": 1.0, "1d": 2.0}
#: Fallback for timeframes without their own entry (30m, 1w).
DEFAULT_SWING_THRESHOLD = 1.0


def load_instruments(path: Path) -> dict[str, dict]:
    """figi and metadata by ticker from config/instruments.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["ticker"].upper(): item for item in data.get("instruments", [])}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Static candle chart from PostgreSQL (one HTML per ticker)"
    )
    parser.add_argument("--ticker", default="SBER", help="one ticker")
    parser.add_argument(
        "--tickers",
        default=None,
        help="comma-separated list, overrides --ticker; one HTML file per ticker",
    )
    parser.add_argument(
        "--tf",
        default="4h",
        help=(
            "timeframe or comma-separated list, e.g. 1h,4h,1d; a list produces "
            "one HTML with a dropdown switcher (default 4h)"
        ),
    )
    parser.add_argument(
        "--swings",
        default="3:3",
        metavar="LEFT:RIGHT",
        help=(
            "mark body-based swing highs/lows: bars on each side that must stay "
            "below/above the pivot body (default 3:3, ADR-041)"
        ),
    )
    parser.add_argument(
        "--swing-thresholds",
        default=None,
        metavar="TF=PCT,...",
        help=(
            "zig-zag filter per timeframe, e.g. 1h=0.5,4h=1.0,1d=2.0 "
            f"(default {','.join(f'{tf}={pct:g}' for tf, pct in DEFAULT_SWING_THRESHOLDS.items())})"
        ),
    )
    parser.add_argument(
        "--no-swings",
        action="store_true",
        help="candles only: do not mark swing highs/lows",
    )
    parser.add_argument("--from", dest="from_date", default=None, help="window start, YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", default=None, help="window end, YYYY-MM-DD")
    parser.add_argument(
        "--strategy",
        default=DEFAULT_STRATEGY,
        help=f"strategy code from the registry (default {DEFAULT_STRATEGY})",
    )
    parser.add_argument(
        "--no-strategy",
        action="store_true",
        help="candles only: no signals and no trades",
    )
    parser.add_argument(
        "--adaptive-ma",
        default=None,
        metavar="PERIOD:PCT",
        help=(
            "draw the baseline MA and both deadband variants, e.g. 20:1.0 "
            "(period 20, deadband 1 percent); ADR-040"
        ),
    )
    parser.add_argument(
        "--max-bars",
        type=int,
        default=DEFAULT_MAX_BARS,
        help=(
            f"keep the last N bars of the window, 0 for no limit "
            f"(default {DEFAULT_MAX_BARS})"
        ),
    )
    parser.add_argument(
        "--weekend-style",
        default="black",
        choices=["black", "markers", "none"],
        help=(
            "weekend bars: 'black' repaints the candles, 'markers' draws the old "
            "open squares, 'none' hides them (default black)"
        ),
    )
    parser.add_argument(
        "--price-grid",
        default="auto",
        metavar="STEP|auto|none",
        help=(
            "horizontal lines at round prices: 'auto' picks a step from "
            "1,2,5,10,20,25,50,100,... keeping <=15 lines, a number sets the step "
            "exactly (1 = whole rubles), 'none' disables the grid (default auto)"
        ),
    )
    parser.add_argument(
        "--no-dividends",
        action="store_true",
        help="skip the ex-dividend markers",
    )
    parser.add_argument("--out", default=None, help="output file, single ticker only")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument(
        "--offline",
        action="store_true",
        help="embed plotly.js in the file (~3.5 MB) instead of loading it from the CDN",
    )
    parser.add_argument("--open", action="store_true", help="open the first file in a browser")
    parser.add_argument(
        "--costs-file", default=str(COSTS_PATH), help="per-instrument spread/slippage config"
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def parse_date(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SystemExit(f"bad date {value!r}, expected YYYY-MM-DD") from exc


def clip_window(
    candles: list[Candle],
    start: date | None,
    end: date | None,
    max_bars: int,
) -> list[Candle]:
    """Display window only: the strategy already ran on the full series."""
    window = [
        candle
        for candle in candles
        if (start is None or candle.open_time.date() >= start)
        and (end is None or candle.open_time.date() <= end)
    ]
    if max_bars and len(window) > max_bars:
        logger.info(
            "window clipped to the last %d of %d bars", max_bars, len(window)
        )
        window = window[-max_bars:]
    return window


def parse_timeframes(value: str) -> list[str]:
    """`1h,4h,1d` -> ordered list without duplicates; unknown values are fatal."""
    valid = [timeframe.value for timeframe in Timeframe]
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts:
        raise SystemExit("--tf needs at least one timeframe")
    unknown = [part for part in parts if part not in valid]
    if unknown:
        raise SystemExit(
            f"unknown timeframe(s): {', '.join(unknown)}; use {', '.join(valid)}"
        )
    ordered: list[str] = []
    for part in parts:
        if part not in ordered:
            ordered.append(part)
    return ordered


def parse_swings(value: str) -> tuple[int, int]:
    """`LEFT:RIGHT` -> (left, right), both >= 1."""
    left_raw, _, right_raw = value.partition(":")
    try:
        left, right = int(left_raw), int(right_raw)
    except ValueError as exc:
        raise SystemExit(f"bad --swings {value!r}, expected LEFT:RIGHT, e.g. 3:3") from exc
    if left < 1 or right < 1:
        raise SystemExit(f"--swings values must be >= 1, got {value!r}")
    return left, right


def parse_swing_thresholds(value: str | None) -> dict[str, float]:
    """`TF=PCT,...` merged over the defaults; a bad entry is fatal."""
    thresholds = dict(DEFAULT_SWING_THRESHOLDS)
    if value is None:
        return thresholds
    for chunk in value.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        timeframe, _, pct_raw = chunk.partition("=")
        timeframe = timeframe.strip()
        try:
            pct = float(pct_raw)
        except ValueError as exc:
            raise SystemExit(
                f"bad --swing-thresholds entry {chunk!r}, expected TF=PCT, e.g. 4h=1.0"
            ) from exc
        if not timeframe or pct < 0:
            raise SystemExit(
                f"bad --swing-thresholds entry {chunk!r}, expected TF=PCT with PCT >= 0"
            )
        thresholds[timeframe] = pct
    return thresholds


def parse_price_grid(value: str) -> tuple[bool, float | None]:
    """`auto` / `none` / `STEP` -> (enabled, explicit step or None)."""
    text = value.strip().lower()
    if text in ("auto", ""):
        return True, None
    if text == "none":
        return False, None
    try:
        step = float(text)
    except ValueError as exc:
        raise SystemExit(
            f"bad --price-grid {value!r}, expected auto, none or a number, e.g. 1"
        ) from exc
    if step <= 0:
        raise SystemExit(f"--price-grid step must be > 0, got {value!r}")
    return True, step


def parse_adaptive(value: str | None) -> tuple[int, float] | None:
    """`PERIOD:PCT` -> (period, percent); both positive."""
    if value is None:
        return None
    period_raw, _, pct_raw = value.partition(":")
    try:
        period = int(period_raw)
        threshold = float(pct_raw)
    except ValueError as exc:
        raise SystemExit(
            f"bad --adaptive-ma {value!r}, expected PERIOD:PCT, e.g. 20:1.0"
        ) from exc
    if period <= 0 or threshold <= 0:
        raise SystemExit(f"--adaptive-ma values must be positive, got {value!r}")
    return period, threshold


def build_overlays(
    full: list[Candle],
    window: list[Candle],
    period: int,
    threshold: float,
) -> list[LineOverlay]:
    """Baseline MA and both deadband variants, aligned to the display window.

    Indicators are computed on the full prepared series and then cut to the
    window by `open_time`: computing them on the window alone would start every
    line with a warmup gap and move the values at the left edge.
    """
    closes = [candle.close for candle in full]
    series = {
        f"SMA{period}": sma(closes, period),
        f"deadband pairwise {threshold:g}%": deadband_ma(
            closes, period, threshold, mode="pairwise"
        ),
        f"deadband cumulative {threshold:g}%": deadband_ma(
            closes, period, threshold, mode="cumulative"
        ),
    }
    position = {candle.open_time: index for index, candle in enumerate(full)}
    indices = [position[candle.open_time] for candle in window]

    styles = {
        f"SMA{period}": ("#7f8c8d", 1.2, "dash"),
        f"deadband pairwise {threshold:g}%": ("#1f6fb2", 1.8, "solid"),
        f"deadband cumulative {threshold:g}%": ("#d9791b", 1.8, "solid"),
    }
    return [
        LineOverlay(
            name=name,
            values=[values[index] for index in indices],
            color=styles[name][0],
            width=styles[name][1],
            dash=styles[name][2],
        )
        for name, values in series.items()
    ]


def output_path(args: argparse.Namespace, ticker: str, timeframes: list[str]) -> Path:
    if args.out:
        if args.tickers:
            raise SystemExit("--out works with a single ticker; use --out-dir for a list")
        return Path(args.out)
    return Path(args.out_dir) / f"{ticker}_{'-'.join(timeframes)}.html"


def chart_one(
    ticker: str,
    candles: list[Candle],
    args: argparse.Namespace,
    dividends: dict[str, tuple],
) -> Path:
    """Build and write one file; returns its path."""
    costs = load_costs(args.costs_file).for_ticker(ticker)
    timeframe = args.timeframes[0]

    trades = []
    signals = []
    note = ""
    if not args.no_strategy:
        strategy = StrategyFactory.create(
            args.strategy,
            timeframe,
            config={"ticker": ticker, "costs": costs},
        )
        result = strategy.run(candles)
        trades = result["trades"]
        signals = result["signals"]
        description = strategy.exit_policy_description()
        fingerprint = description.get("tp_sl_version")
        note = f"{args.strategy}"
        if fingerprint:
            note = f"{note} {fingerprint}"
        if description.get("mode") == "by_rule":
            note = f"{note} by_rule"

    window = clip_window(candles, args.from_date, args.to_date, args.max_bars)
    if not window:
        raise SystemExit(f"{ticker}: the requested window has no bars")

    start, end = window[0].open_time, window[-1].open_time
    visible_trades = [
        trade for trade in trades if trade.entry_time >= start and trade.entry_time <= end
    ]
    visible_signals = [
        signal for signal in signals if start <= signal.timestamp <= end
    ]
    ex_bars = dividends.get(ticker, ())

    overlays: list[LineOverlay] = []
    if args.adaptive:
        period, threshold = args.adaptive
        overlays = build_overlays(candles, window, period, threshold)

    markers = []
    swing_note = ""
    if not args.no_swings:
        left, right = args.swings
        swing_pct = args.swing_thresholds.get(timeframe, DEFAULT_SWING_THRESHOLD)
        swings = find_swings(candles, left=left, right=right, min_move_pct=swing_pct)
        visible_swings = [swing for swing in swings if start <= swing.time <= end]
        markers = swing_markers(visible_swings)
        swing_note = f"swings {left}:{right} {swing_pct:g}%"

    summary = summary_line(
        visible_trades, ticker=ticker, timeframe=timeframe, bars=len(window)
    )
    if args.adaptive:
        summary = f"{summary} · MA{args.adaptive[0]} deadband {args.adaptive[1]:g}%"
    if swing_note:
        summary = f"{summary} · {swing_note}"
    if not costs.is_tradable:
        summary = f"{summary} · GROSS (zero-cost model)"
    title_note = f"{summary} · {note}" if note else summary

    fig = build_figure(
        window,
        ticker=ticker,
        timeframe=timeframe,
        trades=visible_trades,
        signals=visible_signals,
        ex_bars=ex_bars,
        overlays=overlays,
        markers=markers,
        weekend_style=args.weekend_style,
        price_grid=args.price_grid[0],
        price_grid_step=args.price_grid[1],
        title_note=title_note,
    )
    path = write_html(fig, output_path(args, ticker, args.timeframes), offline=args.offline)
    logger.info("%s: %s", ticker, summary)
    return path


def chart_one_multi(
    ticker: str,
    candles_by_tf: dict[str, list[Candle]],
    args: argparse.Namespace,
) -> Path:
    """One HTML with a timeframe dropdown: candles, volume, swing markers.

    Signals and trades are not drawn here: this file exists to look at the
    swing rule itself, before it becomes a strategy (ADR-041). Swings are
    computed on the full prepared series and then cut to the window, so the
    left edge has no warmup gap.
    """
    left, right = args.swings
    series: list[ChartSeries] = []
    for timeframe in args.timeframes:
        candles = candles_by_tf[timeframe]
        window = clip_window(candles, args.from_date, args.to_date, args.max_bars)
        if not window:
            raise SystemExit(f"{ticker}: the requested window has no bars at {timeframe}")
        start, end = window[0].open_time, window[-1].open_time

        markers = []
        note = f"{len(window)} bars"
        if not args.no_swings:
            threshold = args.swing_thresholds.get(timeframe, DEFAULT_SWING_THRESHOLD)
            swings = find_swings(
                candles, left=left, right=right, min_move_pct=threshold
            )
            visible = [swing for swing in swings if start <= swing.time <= end]
            markers = swing_markers(visible)
            highs = sum(1 for swing in visible if swing.is_high)
            lows = len(visible) - highs
            note = (
                f"{note} · swings {left}:{right} {threshold:g}% · "
                f"{highs} high / {lows} low"
            )
        series.append(
            ChartSeries(timeframe=timeframe, candles=window, markers=markers, note=note)
        )
        logger.info("%s %s: %s", ticker, timeframe, note)

    fig = build_multi_figure(
        series,
        ticker=ticker,
        weekend_style=args.weekend_style,
        price_grid=args.price_grid[0],
        price_grid_step=args.price_grid[1],
    )
    return write_html(
        fig, output_path(args, ticker, args.timeframes), offline=args.offline
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    args.from_date = parse_date(args.from_date)
    args.to_date = parse_date(args.to_date)
    args.adaptive = parse_adaptive(args.adaptive_ma)
    args.timeframes = parse_timeframes(args.tf)
    args.swings = parse_swings(args.swings)
    args.swing_thresholds = parse_swing_thresholds(args.swing_thresholds)
    args.price_grid = parse_price_grid(args.price_grid)
    multi = len(args.timeframes) > 1
    if multi and args.adaptive is not None:
        raise SystemExit("--adaptive-ma works in single-timeframe mode only")
    if multi and not args.no_strategy:
        logger.info(
            "multi-timeframe mode draws candles, volume and swings only; "
            "--strategy is ignored"
        )
    load_dotenv(ROOT / ".env")

    instruments = load_instruments(INSTRUMENTS_PATH)
    tickers = (
        [ticker.strip().upper() for ticker in args.tickers.split(",") if ticker.strip()]
        if args.tickers
        else [args.ticker.upper()]
    )
    unknown = [ticker for ticker in tickers if ticker not in instruments]
    if unknown:
        raise SystemExit(
            f"Tickers missing from config/instruments.json: {', '.join(unknown)}"
        )

    history = HistoryManager(broker=None)  # type: ignore[arg-type]

    candles_by_ticker: dict[str, dict[str, list[Candle]]] = {}
    for ticker in tickers:
        candles_by_tf: dict[str, list[Candle]] = {}
        for timeframe in args.timeframes:
            candles = prepare_candles(
                history.get_candles(instruments[ticker]["figi"], Timeframe(timeframe)),
                min_bars=1,
            )
            if not candles:
                raise SystemExit(
                    f"{ticker}: no candles in the market_data table for {timeframe}"
                )
            candles_by_tf[timeframe] = candles
        candles_by_ticker[ticker] = candles_by_tf

    dividends: dict[str, tuple] = {}
    if not args.no_dividends and not multi:
        thresholds = load_dividend_thresholds(THRESHOLDS_PATH)
        calendar = load_dividends(DIVIDENDS_PATH)
        resolved = resolve_events(
            calendar,
            {ticker: frames[args.timeframes[0]] for ticker, frames in candles_by_ticker.items()},
            gap_match_ratio=thresholds.gap_match_ratio,
            t1_settlement_switch=thresholds.t1_settlement_switch,
        )
        dividends = applied_ex_bars(resolved)

    written: list[Path] = []
    for ticker in tickers:
        if multi:
            written.append(chart_one_multi(ticker, candles_by_ticker[ticker], args))
        else:
            written.append(
                chart_one(
                    ticker, candles_by_ticker[ticker][args.timeframes[0]], args, dividends
                )
            )

    for path in written:
        print(path)
    if args.open and written:
        webbrowser.open(written[0].as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
