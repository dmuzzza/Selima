r"""Universe quality report: apply the rules (a)-(c) fixed in ADR-033 item 15.

Reads the frozen universe, the daily candles and the dividend calendar, resolves
every event and writes `debug/universe_quality.md|json`. Nothing is excluded by a
command-line flag: the thresholds live in `config/validation.json`
(`evaluate.universe_quality`) and were recorded before the data was loaded.

    .venv\Scripts\python.exe scripts/universe_quality.py
    .venv\Scripts\python.exe scripts/universe_quality.py --write-universe

`--write-universe` rewrites `config/power_universe.json`: the kept tickers, their
new sha256 and the exclusion reasons. That is a new universe, so it must be
committed and, once a measurement has been made, recorded as a new attempt in the
journal (ADR-033 item 14).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.backtest.dividends import (  # noqa: E402
    load_dividend_thresholds,
    load_dividends,
    resolve_events,
)
from src.backtest.event_study import (  # noqa: E402
    load_power_universe,
    universe_sha256,
)
from src.backtest.universe_quality import (  # noqa: E402
    assess_universe,
    load_quality_thresholds,
    render_markdown,
    universe_payload,
)
from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402

INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"
UNIVERSE_PATH = ROOT / "config" / "power_universe.json"
DIVIDENDS_PATH = ROOT / "config" / "dividends.json"
THRESHOLDS_PATH = ROOT / "config" / "validation.json"
OUT_DIR = ROOT / "debug"


def load_instruments(path: Path) -> dict[str, str]:
    """ticker -> figi for every entry: quality is a data question, not a trading one."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(item["ticker"]).upper(): str(item["figi"])
        for item in data.get("instruments", [])
        if item.get("ticker") and item.get("figi")
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Universe quality report")
    parser.add_argument("--universe-file", default=str(UNIVERSE_PATH))
    parser.add_argument("--timeframe", default="1d")
    parser.add_argument("--tag", default="universe")
    parser.add_argument("--out-dir", default=str(OUT_DIR))
    parser.add_argument(
        "--write-universe",
        action="store_true",
        help="rewrite the universe file with the kept tickers and their new sha256",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    load_dotenv(ROOT / ".env")
    required = ("PG_HOST", "PG_USER", "PG_PASSWORD", "PG_DBNAME")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise SystemExit(f"Missing environment variables: {', '.join(missing)}")

    universe_path = Path(args.universe_file)
    universe = load_power_universe(universe_path)
    instruments = load_instruments(INSTRUMENTS_PATH)
    unknown = [ticker for ticker in universe.tickers if ticker not in instruments]
    if unknown:
        raise SystemExit(
            "Tickers missing from config/instruments.json: " + ", ".join(unknown)
        )

    thresholds = load_quality_thresholds(THRESHOLDS_PATH)
    dividend_thresholds = load_dividend_thresholds(THRESHOLDS_PATH)

    history = HistoryManager(broker=None)  # type: ignore[arg-type]
    timeframe = Timeframe(args.timeframe)
    candles = {
        ticker: history.get_candles(instruments[ticker], timeframe)
        for ticker in universe.tickers
    }
    empty = [ticker for ticker, series in candles.items() if not series]
    if empty:
        raise SystemExit("No candles for: " + ", ".join(empty))

    calendar = load_dividends(DIVIDENDS_PATH)
    resolved = resolve_events(
        calendar,
        candles,
        gap_match_ratio=dividend_thresholds.gap_match_ratio,
        t1_settlement_switch=dividend_thresholds.t1_settlement_switch,
    )

    report = assess_universe(candles, resolved, thresholds)
    markdown = render_markdown(report, universe_sha=universe.sha256)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"universe_quality_{args.tag}.md"
    json_path = out_dir / f"universe_quality_{args.tag}.json"
    md_path.write_text(markdown + "\n", encoding="utf-8", newline="\n")
    payload = {
        "tag": args.tag,
        "timeframe": args.timeframe,
        "universe": {
            "version": universe.version,
            "tickers": len(universe.tickers),
            "sha256": universe.sha256,
        },
        "dividends": {
            "calendar_version": calendar.version,
            "events_total": len(calendar.events),
            "resolved_in_universe": len(resolved),
        },
        **report.describe(),
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    print(
        f"universe {len(report.tickers)}: kept {len(report.kept)}, "
        f"excluded {len(report.excluded)}"
    )
    for item in report.excluded:
        print(f"  EXCLUDED {item.ticker}: " + "; ".join(item.reasons))
    print(f"report: {md_path}")
    print(f"json:   {json_path}")

    if args.write_universe:
        kept = report.kept
        new_sha = universe_sha256(kept)
        base = json.loads(universe_path.read_text(encoding="utf-8"))
        updated = universe_payload(
            base,
            kept,
            report.excluded,
            sha256=new_sha,
            today=date.today(),
            thresholds=thresholds,
        )
        universe_path.write_text(
            json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(
            f"universe written: {len(kept)} tickers, version {updated['version']}, "
            f"sha256 {new_sha[:12]}"
        )
        print("A changed list is a new universe: commit it before the next run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
