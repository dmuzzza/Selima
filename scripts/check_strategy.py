"""Strategy causality check on real candles: look-ahead, fills and live parity.

    uv run python scripts/check_strategy.py --strategy level_breakout --tf 4h --tickers SBER,VTBR

Reads PostgreSQL only (`HistoryManager(broker=None)`), takes the last `--bars`
candles of each slice and answers three questions without a backtest run:

* does the strategy look into the future — `detect_signals(candles[:k])` against
  the signals of the full series on bar `k - 1` (prefix invariance);
* does its simulator fill trades the way the bars allow — entry on the open of
  the bar after the signal, exit not before the entry (execution causality);
* does `check_last_signal(prefix)` agree with `detect_signals(prefix)` — the live
  path and the backtest path must see the same signal on the same bar.

The checks themselves live in `src/backtest/causality.py`. Exit code 0 when every
slice is clean, 1 otherwise.
"""

from __future__ import annotations

import argparse
import inspect
import json
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.backtest.causality import (  # noqa: E402
    ExecutionViolation,
    ParityViolation,
    PrefixViolation,
    StrategyLike,
    audit_causality,
    live_parity_violations,
)
from src.backtest.lookahead_ast import LookaheadFinding, scan_package  # noqa: E402
from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.models import Candle  # noqa: E402
from src.market_data.preparation import prepare_candles  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402
from src.strategies.strategy_factory import StrategyFactory  # noqa: E402
from src.strategies.strategy_registry import get_strategy_class  # noqa: E402

logger = logging.getLogger("check_strategy")

INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
DEFAULT_BARS = 1300
DEFAULT_PREFIXES = 40
DEFAULT_PARITY = 100
DEFAULT_LIMIT = 20


def load_figi(path: Path) -> dict[str, str]:
    """ticker -> figi from config/instruments.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["ticker"].upper(): item["figi"] for item in data.get("instruments", [])}


def parse_list(value: str) -> list[str]:
    parts = [part.strip().upper() for part in value.split(",") if part.strip()]
    if not parts:
        raise SystemExit("empty ticker list")
    return parts


def sample_lengths(minimum: int, maximum: int, count: int) -> list[int]:
    """`count` prefix lengths spread over [minimum, maximum]; 0 means all of them."""
    if maximum < minimum:
        return []
    if count <= 0:
        return list(range(minimum, maximum + 1))
    if count == 1:
        return [maximum]
    step = (maximum - minimum) / (count - 1)
    lengths = {minimum + round(step * index) for index in range(count)}
    return sorted(lengths)


def sample_indices(start: int, stop: int, count: int) -> list[int]:
    """`count` bar indices spread over [start, stop); 0 means every bar."""
    if stop <= start:
        return []
    if count <= 0:
        return list(range(start, stop))
    if count == 1:
        return [stop - 1]
    step = (stop - 1 - start) / (count - 1)
    indices = {start + round(step * index) for index in range(count)}
    return sorted(indices)


@dataclass
class SliceResult:
    """One ticker/timeframe slice: what was checked and what was found."""

    ticker: str
    timeframe: str
    bars: int
    signals: int = 0
    trades: int = 0
    prefixes_checked: int = 0
    parity_checked: int = 0
    prefix: list[PrefixViolation] = field(default_factory=list)
    execution: list[ExecutionViolation] = field(default_factory=list)
    parity: list[ParityViolation] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not (self.prefix or self.execution or self.parity)

    def describe(self) -> list[str]:
        head = (
            f"{self.ticker} {self.timeframe}: {self.bars} bars, {self.signals} signals, "
            f"{self.trades} trades, {self.prefixes_checked} prefixes, "
            f"{self.parity_checked} live bars — "
            + ("clean" if self.clean else "VIOLATIONS")
        )
        lines = [head]
        lines.extend(item.describe() for item in self.prefix)
        lines.extend(item.describe() for item in self.execution)
        lines.extend(item.describe() for item in self.parity)
        return lines


def check_slice(
    strategy: StrategyLike,
    candles: list[Candle],
    *,
    ticker: str = "",
    timeframe: str = "",
    prefixes: int = DEFAULT_PREFIXES,
    parity: int = DEFAULT_PARITY,
    limit: int = DEFAULT_LIMIT,
) -> SliceResult:
    """Run all three checks on one series (no database, no clock)."""
    result = SliceResult(ticker=ticker, timeframe=timeframe, bars=len(candles))
    if not candles:
        return result

    start = max(2, int(getattr(strategy, "min_candles", 2)))
    lengths = sample_lengths(start, len(candles), prefixes)
    report = audit_causality(strategy, candles, lengths=lengths, limit=limit)
    result.signals = report.signals
    result.trades = report.trades
    result.prefixes_checked = report.lengths_checked
    result.prefix = list(report.prefix)
    result.execution = list(report.execution)

    if parity:
        indices = sample_indices(start - 1, len(candles), parity)
        check_last = getattr(strategy, "check_last_signal", None)
        if callable(check_last):
            result.parity = list(
                live_parity_violations(strategy, candles, indices=indices, limit=limit)  # type: ignore[arg-type]
            )
            result.parity_checked = len(indices)
    return result


def strategy_package_findings(strategy_code: str) -> list[LookaheadFinding]:
    """AST look-ahead prefilter over the strategy's own package."""
    module = inspect.getsourcefile(get_strategy_class(strategy_code))
    if not module:
        return []
    return scan_package(module)


def print_static_findings(strategy_code: str) -> None:
    """Static hints are advisory: they never change the exit code."""
    findings = strategy_package_findings(strategy_code)
    if not findings:
        print(f"static {strategy_code}: 0 findings")
        return
    print(f"static {strategy_code}: {len(findings)} finding(s) — advisory, verify by hand")
    for item in findings:
        print("  " + item.describe())


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Causality audit of a strategy on real candles (PostgreSQL)."
    )
    parser.add_argument("--strategy", required=True, help="strategy code from the registry")
    parser.add_argument("--tf", default="4h", help="timeframe: 1h | 4h | 1d (default 4h)")
    parser.add_argument("--tickers", required=True, help="comma-separated tickers")
    parser.add_argument(
        "--bars", type=int, default=DEFAULT_BARS, help=f"last N candles (default {DEFAULT_BARS})"
    )
    parser.add_argument(
        "--prefixes",
        type=int,
        default=DEFAULT_PREFIXES,
        help=f"prefix lengths to check, 0 = all (default {DEFAULT_PREFIXES})",
    )
    parser.add_argument(
        "--parity",
        type=int,
        default=DEFAULT_PARITY,
        help=f"bars to check for live parity, 0 = all (default {DEFAULT_PARITY})",
    )
    parser.add_argument(
        "--limit", type=int, default=DEFAULT_LIMIT, help="stop after N violations per check"
    )
    parser.add_argument(
        "--no-static",
        action="store_true",
        help="skip the AST look-ahead prefilter of the strategy package",
    )
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    load_dotenv(ROOT / ".env")

    tickers = parse_list(args.tickers)
    figi = load_figi(INSTRUMENTS_PATH)
    missing = [ticker for ticker in tickers if ticker not in figi]
    if missing:
        raise SystemExit(f"tickers missing from config/instruments.json: {', '.join(missing)}")

    history = HistoryManager(broker=None)  # type: ignore[arg-type]
    if not args.no_static:
        print_static_findings(args.strategy)

    results: list[SliceResult] = []
    for ticker in tickers:
        strategy = StrategyFactory.create(args.strategy, args.tf, config={"ticker": ticker})
        raw = history.get_candles(figi[ticker], Timeframe(args.tf))
        candles = prepare_candles(raw, min_bars=strategy.min_candles)[-args.bars :]
        if len(candles) < strategy.min_candles:
            logger.warning(
                "%s %s: %d bars < min_candles %d, skipped",
                ticker,
                args.tf,
                len(candles),
                strategy.min_candles,
            )
            continue
        result = check_slice(
            strategy,
            candles,
            ticker=ticker,
            timeframe=args.tf,
            prefixes=args.prefixes,
            parity=args.parity,
            limit=args.limit,
        )
        for line in result.describe():
            print(line)
        results.append(result)

    failed = [item for item in results if not item.clean]
    print(f"\n{len(results) - len(failed)}/{len(results)} slices clean")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
