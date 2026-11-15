r"""Resolve tickers to FIGI and optionally add them to config/instruments.json.

A FIGI is never typed from memory: it comes from `InstrumentsService.shares()` and
must match the ticker inside the expected class code (TQBR, the main MOEX stock
board). One ticker can be listed in several class codes — preferred shares,
depositary receipts, duplicate boards — so an ambiguous match is an error instead
of "take the first": a wrong FIGI silently returns another issuer's candles and
dividends.

    .venv\Scripts\python.exe scripts/tickers_figi_table.py --universe-file config/power_universe.json
    .venv\Scripts\python.exe scripts/tickers_figi_table.py --universe-file config/power_universe.json --write

New entries are written with `"enabled": false` and `"timeframes": ["1d"]`: the
paper stays out of the trading set until it is enabled on purpose, while the
research scripts that look a ticker up by name (`evaluate`, `verdict`,
`fetch_dividends`) see it. `walk_forward` and `pnl_baseline` read only enabled
entries, so their reports stay comparable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.backtest.event_study import load_power_universe  # noqa: E402

DEFAULT_OUT = ROOT / "config" / "instruments.json"
DEFAULT_CLASS_CODE = "TQBR"


@dataclass
class Resolution:
    """Resolved tickers plus everything that prevented a resolution."""

    resolved: dict[str, dict] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)
    warnings: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems


def share_summary(share) -> dict:
    """The fields this project uses from a `Share` object, as plain values."""
    return {
        "figi": str(share.figi),
        "class_code": str(share.class_code or ""),
        "name": str(share.name or ""),
        "tradeable": bool(share.api_trade_available_flag),
        "buyable": bool(share.buy_available_flag),
        "sellable": bool(share.sell_available_flag),
        "liquid": bool(share.liquidity_flag),
    }


def resolve_tickers(
    tickers: Sequence[str], shares: Sequence, *, class_code: str = DEFAULT_CLASS_CODE
) -> Resolution:
    """ticker -> share inside `class_code`, or a stated reason why it failed."""
    result = Resolution()
    wanted_class = class_code.upper()

    for ticker in tickers:
        name = ticker.upper()
        same = [share for share in shares if (share.ticker or "").upper() == name]
        in_class = [
            share for share in same if (share.class_code or "").upper() == wanted_class
        ]
        if not in_class:
            found = (
                ", ".join(sorted({f"{share.class_code}/{share.figi}" for share in same}))
                or "none"
            )
            result.problems[name] = f"no share in {wanted_class} (found: {found})"
            continue
        if len(in_class) > 1:
            figis = ", ".join(sorted(share.figi for share in in_class))
            result.problems[name] = f"ambiguous in {wanted_class}: {figis}"
            continue

        summary = share_summary(in_class[0])
        if not summary["tradeable"]:
            result.problems[name] = f"not tradeable via API ({summary['figi']})"
            continue
        if not (summary["buyable"] and summary["sellable"]):
            result.warnings[name] = (
                f"buy/sell not available today ({summary['figi']}); "
                "the FIGI is still the right one"
            )
        result.resolved[name] = summary

    return result


def check_existing(
    entries: Mapping[str, Mapping[str, object]], shares: Sequence
) -> dict[str, str]:
    """Problems with FIGIs that are already in the config file.

    An existing entry is not re-resolved by ticker: it may sit in another class
    code on purpose. It is checked the other way round — the FIGI must resolve to
    the same ticker, so a copy-paste error is caught.
    """
    by_figi = {str(share.figi): share for share in shares}
    problems: dict[str, str] = {}
    for ticker, entry in entries.items():
        figi = str(entry.get("figi", ""))
        share = by_figi.get(figi)
        if share is None:
            problems[ticker.upper()] = f"figi {figi} is not in shares()"
        elif (share.ticker or "").upper() != ticker.upper():
            problems[ticker.upper()] = (
                f"figi {figi} belongs to {share.ticker or '<no ticker>'}"
            )
    return problems


def bump_version(version: str) -> str:
    """Minor bump of a `major.minor` version; anything else is left alone."""
    parts = version.split(".")
    if len(parts) == 2 and all(part.isdigit() for part in parts):
        return f"{parts[0]}.{int(parts[1]) + 1}"
    return version


def add_missing(
    payload: dict,
    resolved: Mapping[str, Mapping[str, object]],
    *,
    timeframes: Sequence[str],
    today: str,
) -> list[str]:
    """Append resolved tickers that are not in the file yet; return their names.

    Existing entries are not touched: their FIGI, `enabled` flag and timeframe
    list stay as they are. New ones are added disabled and daily-only.
    """
    instruments = payload.get("instruments")
    if not isinstance(instruments, list):
        raise ValueError("instruments.json: 'instruments' must be a list")

    existing = {str(item.get("ticker", "")).upper() for item in instruments}
    added: list[str] = []
    for ticker in sorted(resolved):
        if ticker in existing:
            continue
        instruments.append(
            {
                "figi": str(resolved[ticker]["figi"]),
                "ticker": ticker,
                "enabled": False,
                "timeframes": list(timeframes),
            }
        )
        added.append(ticker)

    if added:
        payload["version"] = bump_version(str(payload.get("version", "")))
        payload["last_updated"] = today
    return added


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Resolve tickers to FIGI")
    parser.add_argument("--tickers", nargs="*", help="explicit ticker list")
    parser.add_argument("--universe-file", help="frozen universe (tickers + sha256)")
    parser.add_argument("--class-code", default=DEFAULT_CLASS_CODE)
    parser.add_argument(
        "--timeframes",
        nargs="*",
        default=["1d"],
        help="timeframes written for a new entry",
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument(
        "--write", action="store_true", help="add missing tickers to the config file"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    load_dotenv(ROOT / ".env")

    token = os.getenv("TINKOFF_API_TOKEN")
    if not token:
        raise SystemExit("TINKOFF_API_TOKEN is not set (environment or .env)")

    if args.universe_file:
        tickers = list(load_power_universe(args.universe_file).tickers)
    elif args.tickers:
        tickers = [ticker.upper() for ticker in args.tickers]
    else:
        raise SystemExit("Give --tickers or --universe-file")

    out_path = Path(args.out)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    entries = {
        str(item.get("ticker", "")).upper(): item
        for item in payload.get("instruments", [])
    }

    from t_tech.invest import Client

    with Client(token) as client:
        shares = list(client.instruments.shares().instruments)

    listed = {ticker: entries[ticker] for ticker in tickers if ticker in entries}
    missing = [ticker for ticker in tickers if ticker not in entries]

    problems = check_existing(listed, shares)
    resolution = resolve_tickers(missing, shares, class_code=args.class_code)

    print(f"{'Ticker':<10} | {'FIGI':<16} | {'Class':<6} | Source | Tradeable | Liquid")
    print("-" * 72)
    for ticker in tickers:
        if ticker in listed:
            figi = str(listed[ticker].get("figi", ""))
            share = next((s for s in shares if str(s.figi) == figi), None)
            summary = share_summary(share) if share is not None else None
            class_code = summary["class_code"] if summary else "?"
            tradeable = str(summary["tradeable"]) if summary else "?"
            liquid = str(summary["liquid"]) if summary else "?"
            print(
                f"{ticker:<10} | {figi:<16} | {class_code:<6} | config | "
                f"{tradeable:<9} | {liquid}"
            )
        elif ticker in resolution.resolved:
            summary = resolution.resolved[ticker]
            print(
                f"{ticker:<10} | {summary['figi']:<16} | {summary['class_code']:<6} | "
                f"api    | {str(summary['tradeable']):<9} | {summary['liquid']}"
            )
        else:
            print(f"{ticker:<10} | {'-':<16} | {'-':<6} | -      | -         | -")

    print()
    print(f"already in config: {len(listed)}, resolved now: {len(resolution.resolved)}")
    if resolution.warnings:
        print("\nWarnings:")
        for ticker, reason in sorted(resolution.warnings.items()):
            print(f"  {ticker}: {reason}")
    if problems:
        print("\nProblems with existing entries:")
        for ticker, reason in sorted(problems.items()):
            print(f"  {ticker}: {reason}")
    if resolution.problems:
        print("\nUnresolved:")
        for ticker, reason in sorted(resolution.problems.items()):
            print(f"  {ticker}: {reason}")

    all_problems = {**problems, **resolution.problems}
    if all_problems:
        print(f"\n{len(all_problems)} ticker(s) failed; nothing written.")
        return 1

    added = add_missing(
        payload,
        resolution.resolved,
        timeframes=args.timeframes,
        today=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    if not args.write:
        print(f"\nDry run: would add {len(added)} entries. Re-run with --write.")
        return 0
    if not added:
        print("\nNothing to add: the config already lists every ticker.")
        return 0

    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\nAdded {len(added)} entries (enabled=false, {', '.join(args.timeframes)}):")
    print("  " + ", ".join(added))
    print(f"version: {payload['version']}, last_updated: {payload['last_updated']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
