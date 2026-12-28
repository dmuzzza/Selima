"""Split-take report: split (ADR-058) against one take on the whole history.

Runs `level_breakout` on the frozen portfolio tickers for 1h and 4h, pools the
closed trades and writes a JSON payload plus a self-contained HTML dashboard.

    uv run python scripts/level_split_report.py --tag split
    uv run python scripts/level_split_report.py --tag split --no-costs

The 1d timeframe is out of scope on purpose: the split eats its profit there
(ADR-058 follow-up). Costs come from `config/costs.json` per instrument and
commissions from `config/commissions.py` (default mode ALL here, the strict
one). Outputs go to out/ (git-ignored).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from scripts.check_strategy import check_slice  # noqa: E402
from src.backtest.costs import CostModel, load_costs  # noqa: E402
from src.backtest.split_report import (  # noqa: E402
    TradeRow,
    buckets,
    build_row,
    by_direction,
    by_hour,
    by_month,
    by_ticker,
    by_ticker_timeframe,
    by_timeframe,
    by_weekday,
    by_year,
    equity_curve,
    exit_breakdown,
    extremes,
    feature_compare,
    summarize,
    takes_breakdown,
)
from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.preparation import prepare_candles  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402
from src.strategies.level_breakout import LevelBreakoutStrategy  # noqa: E402
from src.visualization.split_dashboard import render_dashboard  # noqa: E402

DEFAULT_OUT = ROOT / "out"
INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
PORTFOLIO_PATH = ROOT / "config" / "portfolio.json"
COSTS_PATH = ROOT / "config" / "costs.json"
TIMEFRAMES = ("1h", "4h")
VARIANTS = ("split", "single")
BUCKET_FIELDS = (
    "break_strength_pct",
    "volume_ratio",
    "confirm_age_bars",
    "stop_distance_pct",
    "atr_pct",
    "cap_distance_pct",
)
AUDIT_BARS = 1300
AUDIT_PREFIXES = 5


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Split-take report over the full history")
    parser.add_argument("--tag", default="split", help="output name")
    parser.add_argument("--tickers", default="", help="comma-separated; default: portfolio.json")
    parser.add_argument("--timeframes", default=",".join(TIMEFRAMES), help="1h,4h")
    parser.add_argument("--limit", type=int, default=0, help="first N tickers, 0 = all")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("--no-costs", action="store_true", help="sensitivity: zero spread/slippage")
    parser.add_argument(
        "--commission-mode",
        default="ALL",
        choices=("ALL", "LONG_ONLY", "SHORT_ONLY", "NONE"),
        help="commission mode for both variants (default ALL, the strict one)",
    )
    parser.add_argument("--no-audit", action="store_true", help="skip the causality audit")
    parser.add_argument("--audit-bars", type=int, default=AUDIT_BARS, help="bars per audit slice")
    parser.add_argument("--no-html", action="store_true", help="JSON only")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def load_tickers(path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [str(ticker) for ticker in data.get("tickers", [])]


def load_figi(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(item["ticker"]).upper(): str(item["figi"]) for item in data["instruments"]}


def variant_config(
    variant: str, costs: CostModel | None, commission_mode: str
) -> dict[str, Any]:
    """Strategy config for one variant: same everything except the take ladder."""
    config: dict[str, Any] = {"commission_mode": commission_mode}
    if costs is not None:
        config["costs"] = costs
    if variant == "single":
        config["tp_parts"] = 1
    return config


def run_slice(
    candles: list[Any],
    ticker: str,
    timeframe: str,
    variant: str,
    costs: CostModel | None,
    commission_mode: str,
) -> list[TradeRow]:
    """Run one strategy variant on one slice and turn closed trades into rows."""
    strategy = LevelBreakoutStrategy(timeframe, variant_config(variant, costs, commission_mode))
    result = strategy.run(candles)
    signals = {int(signal.candle_index): signal for signal in result["signals"]}
    rows: list[TradeRow] = []
    for trade in result["trades"]:
        if trade.exit_price is None:
            continue
        signal = signals.get(int(trade.entry_index) - 1)
        if signal is None:
            continue
        rows.append(
            build_row(
                trade,
                signal,
                candles,
                ticker=ticker,
                timeframe=timeframe,
                variant=variant,
            )
        )
    return rows


def audit_slice(
    candles: list[Any],
    ticker: str,
    timeframe: str,
    costs: CostModel | None,
    commission_mode: str,
    bars: int,
) -> dict[str, Any]:
    """Causality audit on the last `bars` bars of the slice."""
    strategy = LevelBreakoutStrategy(timeframe, variant_config("split", costs, commission_mode))
    result = check_slice(
        strategy,
        candles[-bars:],
        ticker=ticker,
        timeframe=timeframe,
        prefixes=AUDIT_PREFIXES,
        parity=0,
        limit=3,
    )
    return {
        "ticker": ticker,
        "timeframe": timeframe,
        "bars": min(len(candles), bars),
        "signals": result.signals,
        "trades": result.trades,
        "prefixes": result.prefixes_checked,
        "violations": [item.describe() for item in result.prefix]
        + [item.describe() for item in result.execution],
        "clean": result.clean,
    }


def describe_variant(rows: list[TradeRow], variant: str) -> dict[str, Any]:
    """Everything the dashboard needs for one variant."""
    best, worst = extremes(rows, limit=10)
    return {
        "variant": variant,
        "summary": summarize(rows).describe(),
        "by_timeframe": [
            {"timeframe": tf, **summary.describe()} for tf, summary in by_timeframe(rows)
        ],
        "by_ticker": [
            {"ticker": ticker, **summary.describe()} for ticker, summary in by_ticker(rows)
        ],
        "by_ticker_timeframe": [
            {"ticker": ticker, "timeframe": timeframe, **summary.describe()}
            for ticker, timeframe, summary in by_ticker_timeframe(rows)
        ],
        "by_direction": [
            {"direction": name, **summary.describe()} for name, summary in by_direction(rows)
        ],
        "by_month": [month.describe() for month in by_month(rows)],
        "by_year": [
            {"year": year, **summary.describe()} for year, summary in by_year(rows)
        ],
        "by_weekday": [
            {"weekday": day, **summary.describe()} for day, summary in by_weekday(rows)
        ],
        "by_hour": [{"hour": hour, **summary.describe()} for hour, summary in by_hour(rows)],
        "exit_breakdown": [
            {"kind": kind, "trades": count, "net": round(net, 2)}
            for kind, count, net in exit_breakdown(rows)
        ],
        "takes_breakdown": [
            {"takes": takes, "trades": count, "net": round(net, 2)}
            for takes, count, net in takes_breakdown(rows)
        ],
        "features": [item.describe() for item in feature_compare(rows)],
        "buckets": [
            {
                "field": field,
                "rows": [
                    {"label": label, **summary.describe()}
                    for label, summary in buckets(rows, field)
                ],
            }
            for field in BUCKET_FIELDS
        ],
        "equity": [
            {"date": date, "net": round(net, 2)} for date, net in equity_curve(rows)
        ],
        "best_trades": [
            {
                "ticker": row.ticker,
                "timeframe": row.timeframe,
                "entry": row.entry_time.strftime("%Y-%m-%d %H:%M"),
                "direction": row.direction,
                "pnl": round(row.pnl_net, 2),
                "takes": row.takes,
                "stop_kind": row.stop_kind,
            }
            for row in best
        ],
        "worst_trades": [
            {
                "ticker": row.ticker,
                "timeframe": row.timeframe,
                "entry": row.entry_time.strftime("%Y-%m-%d %H:%M"),
                "direction": row.direction,
                "pnl": round(row.pnl_net, 2),
                "takes": row.takes,
                "stop_kind": row.stop_kind,
            }
            for row in worst
        ],
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.ERROR,
        format="%(levelname)s %(name)s: %(message)s",
    )
    load_dotenv(ROOT / ".env")
    required = ("PG_HOST", "PG_USER", "PG_PASSWORD", "PG_DBNAME")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise SystemExit(f"Missing environment variables: {', '.join(missing)}")

    tickers = [ticker.strip().upper() for ticker in args.tickers.split(",") if ticker.strip()]
    if not tickers:
        tickers = load_tickers(PORTFOLIO_PATH)
    if args.limit:
        tickers = tickers[: args.limit]
    timeframes = [tf.strip() for tf in args.timeframes.split(",") if tf.strip()]
    figi = load_figi(INSTRUMENTS_PATH)
    unknown = [ticker for ticker in tickers if ticker not in figi]
    if unknown:
        raise SystemExit(f"Tickers missing from config/instruments.json: {', '.join(unknown)}")

    costs_config = None if args.no_costs else load_costs(COSTS_PATH)
    history = HistoryManager(broker=None)  # type: ignore[arg-type]
    rows: dict[str, list[TradeRow]] = {variant: [] for variant in VARIANTS}
    audits: list[dict[str, Any]] = []
    slices: list[dict[str, Any]] = []

    for ticker in tickers:
        for timeframe in timeframes:
            raw = history.get_candles(figi[ticker], Timeframe(timeframe))
            if len(raw) < 2:
                slices.append({"ticker": ticker, "timeframe": timeframe, "bars": 0, "skipped": True})
                continue
            probe = LevelBreakoutStrategy(timeframe)
            candles = prepare_candles(raw, min_bars=probe.min_candles)
            if not candles:
                slices.append({"ticker": ticker, "timeframe": timeframe, "bars": 0, "skipped": True})
                continue
            costs = None if costs_config is None else costs_config.for_ticker(ticker)
            for variant in VARIANTS:
                rows[variant].extend(
                    run_slice(candles, ticker, timeframe, variant, costs, args.commission_mode)
                )
            if not args.no_audit:
                audits.append(
                    audit_slice(
                        candles, ticker, timeframe, costs, args.commission_mode, args.audit_bars
                    )
                )
            slices.append(
                {
                    "ticker": ticker,
                    "timeframe": timeframe,
                    "bars": len(candles),
                    "first": candles[0].open_time.strftime("%Y-%m-%d"),
                    "last": candles[-1].open_time.strftime("%Y-%m-%d"),
                }
            )
            print(f"{ticker} {timeframe}: bars={len(candles)}", flush=True)

    payload: dict[str, Any] = {
        "meta": {
            "tickers": tickers,
            "timeframes": timeframes,
            "commission_mode": args.commission_mode,
            "costs": "config/costs.json per ticker" if not args.no_costs else "disabled",
            "slices": slices,
            "audit_bars": args.audit_bars,
            "audit_prefixes": AUDIT_PREFIXES,
        },
        "variants": {
            variant: describe_variant(rows[variant], variant) for variant in VARIANTS
        },
        "audit": audits,
    }

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"level_split_{args.tag}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    split = payload["variants"]["split"]["summary"]
    single = payload["variants"]["single"]["summary"]
    print(
        f"split : trades={split['trades']} win={split['win_rate']}% net={split['net']:+.0f} "
        f"pf={split['profit_factor']} dd={split['max_drawdown']:.0f}"
    )
    print(
        f"single: trades={single['trades']} win={single['win_rate']}% net={single['net']:+.0f} "
        f"pf={single['profit_factor']} dd={single['max_drawdown']:.0f}"
    )
    if audits:
        dirty = [item for item in audits if not item["clean"]]
        print(f"audit : {len(audits) - len(dirty)}/{len(audits)} slices clean")
    print(f"json: {json_path}")

    if not args.no_html:
        html_path = out_dir / f"level_split_{args.tag}.html"
        html_path.write_text(render_dashboard(payload), encoding="utf-8")
        print(f"html: {html_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
