r"""Load daily candles from a fixed start date, in chunks, additively.

The universe of the event idea needs one long daily series per ticker from the
same date, otherwise sigma and the event count are measured on different windows.
The loader asks the API for three-year pieces with a small overlap
(`src/market_data/daily_load.py`) and stores them through the existing upsert, so
a re-run neither duplicates rows nor shortens a series that is already longer.

The start date is a parameter, not "N days back": a run repeated tomorrow must
cover the same beginning. The ticker list comes from `--universe-file` (frozen,
hash-checked) or from every entry of `config/instruments.json` — `enabled` is a
trading flag, not a reason to leave a ticker without candles.

    .venv\\Scripts\\python.exe scripts/load_daily_history.py --start 2020-01-01 --universe-file config/power_universe.json
    .venv\\Scripts\\python.exe scripts/load_daily_history.py --start 2020-01-01 --tickers SBER GAZP
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import UTC, date, datetime, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.backtest.event_study import load_power_universe  # noqa: E402
from src.brokers.broker_factory import BrokerFactory  # noqa: E402
from src.market_data.candle_loader import CandleLoader  # noqa: E402
from src.market_data.daily_load import (  # noqa: E402
    DEFAULT_CHUNK_DAYS,
    DEFAULT_OVERLAP_DAYS,
    load_daily_range,
)
from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402

INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
DEFAULT_START = date(2020, 1, 1)

logger = logging.getLogger("load_daily_history")


def load_instruments(path: Path) -> dict[str, str]:
    """ticker -> figi for every entry, enabled or not: loading data is not trading."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(item["ticker"]).upper(): str(item["figi"])
        for item in data.get("instruments", [])
        if item.get("ticker") and item.get("figi")
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Load daily candles from a fixed start")
    parser.add_argument("--start", default=DEFAULT_START.isoformat())
    parser.add_argument("--end", default=None, help="default: today (UTC)")
    parser.add_argument("--tickers", nargs="*", help="explicit ticker list")
    parser.add_argument("--universe-file", help="frozen universe (tickers + sha256)")
    parser.add_argument("--chunk-days", type=int, default=DEFAULT_CHUNK_DAYS)
    parser.add_argument("--overlap-days", type=int, default=DEFAULT_OVERLAP_DAYS)
    parser.add_argument("--limit", type=int, help="first N tickers only")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    token = os.getenv("TINKOFF_API_TOKEN")
    if not token:
        raise SystemExit("TINKOFF_API_TOKEN is not set (environment or .env)")

    start = datetime.combine(date.fromisoformat(args.start), time.min, tzinfo=UTC)
    end_date = date.fromisoformat(args.end) if args.end else datetime.now(UTC).date()
    end = datetime.combine(end_date, time.min, tzinfo=UTC)
    if end <= start:
        raise SystemExit("--end must be after --start")

    available = load_instruments(INSTRUMENTS_PATH)
    if args.universe_file:
        tickers = list(load_power_universe(args.universe_file).tickers)
    elif args.tickers:
        tickers = [ticker.upper() for ticker in args.tickers]
    else:
        tickers = sorted(available)
    if args.limit:
        tickers = tickers[: args.limit]

    unknown = [ticker for ticker in tickers if ticker not in available]
    if unknown:
        raise SystemExit(
            "Tickers missing from config/instruments.json: " + ", ".join(unknown)
        )

    broker = BrokerFactory.create("sdk", token)
    history = HistoryManager(broker)
    loader = CandleLoader(history, broker)

    print(f"start {start.date()} -> {end.date()}, chunks of {args.chunk_days} days "
          f"(overlap {args.overlap_days}), tickers {len(tickers)}")

    failures: list[str] = []
    total_fetched = 0
    print(f"{'Ticker':<10} | {'Bars':>6} | {'First':<10} | {'Last':<10} | "
          f"{'Fetched':>7} | Status")
    print("-" * 74)

    for ticker in tickers:
        figi = available[ticker]
        stats = load_daily_range(
            loader,
            figi=figi,
            ticker=ticker,
            start=start,
            end=end,
            chunk_days=args.chunk_days,
            overlap_days=args.overlap_days,
        )
        total_fetched += stats.fetched

        stored = history.get_candles(figi, Timeframe.D1)
        if stored:
            first = min(candle.open_time for candle in stored).date()
            last = max(candle.open_time for candle in stored).date()
            print(f"{ticker:<10} | {len(stored):>6} | {first} | {last} | "
                  f"{stats.fetched:>7} | ok")
        else:
            print(f"{ticker:<10} | {0:>6} | {'-':<10} | {'-':<10} | "
                  f"{stats.fetched:>7} | no candles")

        if not stats.ok or not stored:
            failures.append(ticker)
            for error in stats.errors:
                print(f"  ! {ticker}: {error}")

    print()
    print(f"tickers: {len(tickers)}, failed: {len(failures)}, "
          f"candles fetched: {total_fetched}")
    if failures:
        print("failed: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
