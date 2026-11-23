"""H2a power check: trade counts and outcome dispersion, no returns (ADR-038).

Prints only counts, sigma of the three-bar outcome and the MDE derived from them.
No mean, median, sign or hit rate: those are results and belong to `evaluate`.

    .venv\\Scripts\\python.exe scripts/h2a_power.py --tag h2a-power
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.backtest.anomaly_reversal import (  # noqa: E402
    AnomalyRules,
    AnomalyTrade,
    count_trades,
    sigma_bps,
)
from src.backtest.dividends import (  # noqa: E402
    applied_ex_bars,
    load_dividends,
    resolve_events,
)
from src.backtest.evaluate import mde_from_sigma, trades_needed  # noqa: E402
from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.preparation import prepare_candles  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402

MSK = ZoneInfo("Europe/Moscow")
INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
PORTFOLIO_PATH = ROOT / "config" / "portfolio.json"
VALIDATION_PATH = ROOT / "config" / "validation.json"
DEFAULT_TAG = "h2a-power"

# Frozen before the count (ADR-038): the ladder is walked only while the train
# sample is too small, and only by the number of trades.
LADDER: tuple[tuple[float, float], ...] = ((2.5, 1.5), (2.0, 1.5), (2.0, 1.0))


def load_figi_map() -> dict[str, str]:
    data = json.loads(INSTRUMENTS_PATH.read_text(encoding="utf-8"))
    return {
        str(item["ticker"]).upper(): str(item["figi"])
        for item in data.get("instruments", [])
        if item.get("ticker") and item.get("figi")
    }


def load_main_tickers() -> list[str]:
    data = json.loads(PORTFOLIO_PATH.read_text(encoding="utf-8"))
    return [str(ticker).upper() for ticker in data["tickers"]]


def load_validation() -> dict:
    return json.loads(VALIDATION_PATH.read_text(encoding="utf-8"))


def split_train(
    trades: list[AnomalyTrade], sealed_start: date
) -> tuple[list[AnomalyTrade], list[AnomalyTrade]]:
    train: list[AnomalyTrade] = []
    sealed: list[AnomalyTrade] = []
    for trade in trades:
        day = trade.entry_time.astimezone(MSK).date()
        (sealed if day >= sealed_start else train).append(trade)
    return train, sealed


def count_by_year(trades: list[AnomalyTrade]) -> dict[int, int]:
    counts: dict[int, int] = defaultdict(int)
    for trade in trades:
        counts[trade.entry_time.astimezone(MSK).year] += 1
    return dict(sorted(counts.items()))


def build_payload(
    *,
    rules: AnomalyRules,
    train: list[AnomalyTrade],
    sealed: list[AnomalyTrade],
    results: list[tuple[AnomalyRules, list[AnomalyTrade], list[AnomalyTrade]]],
    threshold: int | None,
    target_bps: float,
    sealed_start: date,
) -> dict:
    """The report body. Dispersion and counts only: a mean is a result (ADR-038)."""
    sigma = sigma_bps(train)
    mde = mde_from_sigma(sigma, len(train), alpha=0.05, power=0.8, n_trials=1)
    per_ticker: dict[str, int] = defaultdict(int)
    for trade in train:
        per_ticker[trade.ticker] += 1
    train_years = count_by_year(train)
    sealed_years = count_by_year(sealed)
    return {
        "rules": rules.describe(),
        "threshold": threshold,
        "target_edge_bps": target_bps,
        "sealed_start": sealed_start.isoformat(),
        "train_trades": len(train),
        "sealed_trades": len(sealed),
        "sigma_bps": sigma,
        "mde_bps": mde,
        "per_ticker": dict(per_ticker),
        "per_year": {
            str(year): {
                "train": train_years.get(year, 0),
                "sealed": sealed_years.get(year, 0),
            }
            for year in sorted(set(train_years) | set(sealed_years))
        },
        "ladder": [
            {
                "atr_multiple": cell_rules.atr_multiple,
                "volume_multiple": cell_rules.volume_multiple,
                "train_trades": len(cell_train),
                "sealed_trades": len(cell_sealed),
                "sigma_bps": sigma_bps(cell_train),
            }
            for cell_rules, cell_train, cell_sealed in results
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="H2a power check (counts only)")
    parser.add_argument("--tag", default=DEFAULT_TAG)
    parser.add_argument(
        "--min-trades",
        type=int,
        default=None,
        help="train trades required by the ladder; default: trades_needed at target",
    )
    args = parser.parse_args(argv)

    load_dotenv(ROOT / ".env")
    validation = load_validation()
    evaluate_cfg = validation["evaluate"]
    sealed_start = date.fromisoformat(str(evaluate_cfg["sealed_start"]))
    target_bps = float(evaluate_cfg["target_edge_bps"])

    figi_map = load_figi_map()
    tickers = load_main_tickers()
    missing = [ticker for ticker in tickers if ticker not in figi_map]
    if missing:
        raise SystemExit("tickers missing from config/instruments.json: " + ", ".join(missing))

    history = HistoryManager(broker=None)  # type: ignore[arg-type]
    candles_by_ticker = {}
    for ticker in tickers:
        candles = history.get_candles(figi_map[ticker], Timeframe.H1)
        if candles:
            candles_by_ticker[ticker] = candles
    empty = [ticker for ticker in tickers if ticker not in candles_by_ticker]
    if empty:
        print("no 1h candles: " + ", ".join(empty))

    calendar = load_dividends()
    resolved = resolve_events(calendar, candles_by_ticker)
    ex_bars = applied_ex_bars(resolved)
    ex_dates = {
        ticker: frozenset(moment.astimezone(MSK).date() for moment in moments)
        for ticker, moments in ex_bars.items()
    }

    print(f"tickers with 1h data: {len(candles_by_ticker)} of {len(tickers)}")
    print(f"sealed_start: {sealed_start} | target_edge_bps: {target_bps:g}")
    print()

    results = []
    for atr_multiple, volume_multiple in LADDER:
        rules = AnomalyRules(atr_multiple=atr_multiple, volume_multiple=volume_multiple)
        trades: list[AnomalyTrade] = []
        for ticker, candles in candles_by_ticker.items():
            prepared = prepare_candles(candles, min_bars=rules.min_bars)
            trades.extend(
                count_trades(
                    ticker,
                    prepared,
                    rules,
                    ex_dates=ex_dates.get(ticker, frozenset()),
                )
            )
        train, sealed = split_train(trades, sealed_start)
        results.append((rules, train, sealed))

    print(f"{'cell (atr x volume)':<22} {'train':>7} {'post-sealed':>12} {'sigma bps':>10} {'MDE bps':>8}")
    print("-" * 66)
    for rules, train, sealed in results:
        sigma = sigma_bps(train)
        mde = mde_from_sigma(sigma, len(train), alpha=0.05, power=0.8, n_trials=1)
        sigma_text = "n/a" if sigma is None else f"{sigma:.0f}"
        mde_text = "n/a" if mde is None else f"{mde:.0f}"
        print(
            f"{rules.atr_multiple:>4.1f} x {rules.volume_multiple:>3.1f}      "
            f"{len(train):>7} {len(sealed):>12} {sigma_text:>10} {mde_text:>8}"
        )

    print()
    base_sigma = sigma_bps(results[0][1])
    needed = trades_needed(
        target_bps=target_bps, sigma=base_sigma, alpha=0.05, power=0.8, n_trials=1
    )
    print(
        f"trades needed for {target_bps:g} bps at sigma {base_sigma:.0f} bps "
        f"(alpha 0.05, power 0.8, 1 trial): {needed}"
    )
    threshold = args.min_trades if args.min_trades is not None else needed
    print(f"ladder threshold in use: {threshold}")

    print()
    print("per-ticker train counts, chosen cell:")
    chosen = None
    for rules, train, sealed in results:
        if threshold is not None and len(train) >= threshold:
            chosen = (rules, train, sealed)
            break
    if chosen is None:
        print("  no cell reaches the threshold: the idea is underpowered")
        return 0

    rules, train, sealed = chosen
    per_ticker: dict[str, int] = defaultdict(int)
    for trade in train:
        per_ticker[trade.ticker] += 1
    print(f"  cell {rules.atr_multiple} x {rules.volume_multiple}, train {len(train)}")
    for ticker in sorted(per_ticker, key=lambda name: -per_ticker[name]):
        print(f"  {ticker:<8} {per_ticker[ticker]:>5}")

    print()
    print("per-year counts (train | post-sealed):")
    train_years = count_by_year(train)
    sealed_years = count_by_year(sealed)
    for year in sorted(set(train_years) | set(sealed_years)):
        print(f"  {year}  {train_years.get(year, 0):>5} | {sealed_years.get(year, 0):>5}")

    sigma = sigma_bps(train)
    mde = mde_from_sigma(sigma, len(train), alpha=0.05, power=0.8, n_trials=1)
    print()
    print(f"chosen cell sigma: {sigma:.0f} bps, MDE: {mde:.0f} bps, target {target_bps:g} bps")
    print("power gate: " + ("passes" if mde is not None and mde <= target_bps else "fails"))

    out = ROOT / "debug" / f"{args.tag}.json"
    payload = build_payload(
        rules=rules,
        train=train,
        sealed=sealed,
        results=results,
        threshold=threshold,
        target_bps=target_bps,
        sealed_start=sealed_start,
    )
    out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"report: debug/{args.tag}.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
