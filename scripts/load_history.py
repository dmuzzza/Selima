r"""Load candles of any timeframe from a fixed start date, in chunks, additively.

A series has to start at the same date for every ticker, otherwise sigma and the
signal count are measured on different windows (ADR-036). The loader asks the API
for pieces sized by the documented limits of the timeframe
(`src/market_data/daily_load.py`) and stores them through the existing upsert, so
a re-run neither duplicates rows nor shortens a series that is already longer.

The start date is a parameter, not "N days back": a run repeated tomorrow must
cover the same beginning. The ticker list comes from `--universe-file` (frozen,
hash-checked) or from every entry of `config/instruments.json` — `enabled` is a
trading flag, not a reason to leave a ticker without candles.

    .venv\\Scripts\\python.exe scripts/load_history.py --timeframe 1d --start 2020-01-01 --universe-file config/power_universe.json
    .venv\\Scripts\\python.exe scripts/load_history.py --timeframe 1h --start 2020-01-01 --tickers SBER GAZP LKOH
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.backtest.event_study import load_power_universe  # noqa: E402
from src.brokers.broker_factory import BrokerFactory  # noqa: E402
from src.market_data.candle_loader import CandleLoader  # noqa: E402
from src.market_data.daily_load import (  # noqa: E402
    default_chunk_settings,
    load_range,
)
from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402

INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
DEFAULT_START = date(2020, 1, 1)

# A resumed run must not re-download what is already stored. The first trading
# day of 2020 is 01-03 (01-01 and 01-02 are holidays), so the start is checked
# with a slack; the tail is checked against the freshest bar of the timeframe,
# with room for a weekend plus a holiday. Intact boundaries do not prove a whole
# series: the longest gap must stay under a lost chunk. Measured on the 1h data:
# the 2022 halt is 26 d 10 h, the longest legitimate suspension (ABIO, ABRD) is
# 30 d 15 h, a lost 89-day chunk leaves 83 days (ALRS, AKRN). 45 days sits
# between them (ADR-037).
SKIP_START_SLACK_DAYS = 10
SKIP_FRESHNESS_DAYS = 3
SKIP_MAX_GAP_DAYS = 45

logger = logging.getLogger("load_history")


def is_complete(
    bounds: tuple[datetime, datetime] | None,
    *,
    start: datetime,
    newest: datetime | None,
    max_gap: timedelta | None = None,
) -> bool:
    """True when the stored series already covers the requested range.

    A series that begins after `start` is *not* treated as complete: a ticker
    listed in 2023 legitimately starts later, and nothing in the database tells
    that apart from a load that stopped early, so it is fetched again. The same
    goes for an internal gap longer than `SKIP_MAX_GAP_DAYS`: the boundaries look
    intact, but a chunk in the middle is missing.
    """
    if bounds is None or newest is None:
        return False
    if max_gap is not None and max_gap > timedelta(days=SKIP_MAX_GAP_DAYS):
        return False
    first, last = bounds
    return (
        first <= start + timedelta(days=SKIP_START_SLACK_DAYS)
        and last >= newest - timedelta(days=SKIP_FRESHNESS_DAYS)
    )


def load_instruments(path: Path) -> dict[str, str]:
    """ticker -> figi for every entry, enabled or not: loading data is not trading."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(item["ticker"]).upper(): str(item["figi"])
        for item in data.get("instruments", [])
        if item.get("ticker") and item.get("figi")
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Load candles of any timeframe")
    parser.add_argument(
        "--timeframe",
        default="1d",
        choices=[timeframe.value for timeframe in Timeframe],
        help="default: 1d",
    )
    parser.add_argument("--start", default=DEFAULT_START.isoformat())
    parser.add_argument("--end", default=None, help="default: today (UTC)")
    parser.add_argument("--tickers", nargs="*", help="explicit ticker list")
    parser.add_argument("--universe-file", help="frozen universe (tickers + sha256)")
    parser.add_argument(
        "--chunk-days",
        type=int,
        default=None,
        help="default: from the documented limits of the timeframe",
    )
    parser.add_argument(
        "--overlap-days",
        type=int,
        default=None,
        help="default: from the documented limits of the timeframe",
    )
    parser.add_argument("--limit", type=int, help="first N tickers only")
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="skip a ticker whose stored series already covers the range",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    token = os.getenv("TINKOFF_API_TOKEN")
    if not token:
        raise SystemExit("TINKOFF_API_TOKEN is not set (environment or .env)")

    timeframe = Timeframe(args.timeframe)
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

    chunk_days, overlap_days = default_chunk_settings(timeframe)
    if args.chunk_days is not None:
        chunk_days = args.chunk_days
    if args.overlap_days is not None:
        overlap_days = args.overlap_days

    broker = BrokerFactory.create("sdk", token)
    history = HistoryManager(broker)
    loader = CandleLoader(history, broker)

    print(f"{timeframe.value}: start {start.date()} -> {end.date()}, "
          f"chunks of {chunk_days} days (overlap {overlap_days}), "
          f"tickers {len(tickers)}")

    failures: list[str] = []
    total_fetched = 0
    skipped = 0
    newest = history.get_latest_open_time(timeframe) if args.skip_existing else None
    print(f"{'Ticker':<10} | {'Bars':>6} | {'First':<16} | {'Last':<16} | "
          f"{'Fetched':>7} | Status")
    print("-" * 84)

    for ticker in tickers:
        figi = available[ticker]
        if args.skip_existing and is_complete(
            history.get_bounds(figi, timeframe),
            start=start,
            newest=newest,
            max_gap=history.get_max_gap(figi, timeframe),
        ):
            skipped += 1
            print(f"{ticker:<10} | {'-':>6} | {'-':<16} | {'-':<16} | {'-':>7} | skip")
            continue

        stats = load_range(
            loader,
            figi=figi,
            ticker=ticker,
            start=start,
            end=end,
            timeframe=timeframe,
            chunk_days=chunk_days,
            overlap_days=overlap_days,
        )
        total_fetched += stats.fetched

        stored = history.get_candles(figi, timeframe)
        # The status column must tell the truth: a ticker with a failed chunk has
        # rows, but its series is short (LSNGP 1h lost 89 days and still printed
        # "ok" before this).
        status = "ok" if stats.ok and stored else ("partial" if stored else "no candles")
        if stored:
            first = min(candle.open_time for candle in stored)
            last = max(candle.open_time for candle in stored)
            print(f"{ticker:<10} | {len(stored):>6} | "
                  f"{first.strftime('%Y-%m-%d %H:%M'):<16} | "
                  f"{last.strftime('%Y-%m-%d %H:%M'):<16} | "
                  f"{stats.fetched:>7} | {status}")
        else:
            print(f"{ticker:<10} | {0:>6} | {'-':<16} | {'-':<16} | "
                  f"{stats.fetched:>7} | {status}")

        if not stats.ok or not stored:
            failures.append(ticker)
            for error in stats.errors:
                print(f"  ! {ticker}: {error}")

    print()
    print(f"tickers: {len(tickers)}, skipped: {skipped}, failed: {len(failures)}, "
          f"candles fetched: {total_fetched}")
    if failures:
        print("failed: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
