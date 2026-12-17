"""Screening audit of candlestick pattern trades: why so many stops (ADR-048).

    uv run python scripts/pattern_audit.py --tickers MGNT,T,VTBR,SBER,GAZP

Reads PostgreSQL only, builds the same test TP/SL plans as the snapshot page
(ADR-047) and prints a Markdown report: the condition matrix for longs and for
shorts, the matrix by formation, the excursion distribution, the ATR exit grid
and the fate of the trades the 30-bar cap left open.

Screening only. A filter that looks promising is a new hypothesis and needs a
journal slot (ADR-029); nothing here is a verdict.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.market_data.history_manager import HistoryManager  # noqa: E402
from src.market_data.preparation import prepare_candles  # noqa: E402
from src.market_data.timeframe import Timeframe  # noqa: E402
from src.visualization.pattern_audit import (  # noqa: E402
    GridCell,
    InversionRow,
    Row,
    TradeCase,
    audit,
    audit_patterns,
    build_cases,
    exit_grid,
    exit_timing,
    inversion_rows,
    open_fate,
    random_baseline,
    summarize_excursions,
)
from src.visualization.pattern_audit_report import render_report  # noqa: E402
from src.visualization.patterns import BULL, find_patterns, split_non_trading  # noqa: E402
from src.visualization.trade_plan import DEFAULT_MAX_BARS, DEFAULT_SL_PAD_BPS, plan_trades  # noqa: E402

logger = logging.getLogger("pattern_audit")

DEFAULT_TICKERS = ("MGNT", "T", "VTBR", "SBER", "GAZP")
DEFAULT_TFS = ("1h", "4h", "1d")
DEFAULT_BARS = 1300
DEFAULT_OUT = ROOT / "out" / "pattern_audit.md"
DEFAULT_JSON = ROOT / "out" / "pattern_audit.json"
DEFAULT_HTML = ROOT / "out" / "pattern_audit.html"
INSTRUMENTS_PATH = ROOT / "config" / "instruments.json"


def load_figi(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["ticker"].upper(): item["figi"] for item in data.get("instruments", [])}


def parse_list(value: str) -> list[str]:
    parts = [part.strip().upper() for part in value.split(",") if part.strip()]
    if not parts:
        raise SystemExit("empty list")
    return parts


def parse_timeframes(value: str) -> list[str]:
    valid = [timeframe.value for timeframe in Timeframe]
    parts = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [part for part in parts if part not in valid]
    if unknown:
        raise SystemExit(f"unknown timeframe(s): {', '.join(unknown)}; use {', '.join(valid)}")
    return parts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pattern trade audit: why so many stops")
    parser.add_argument("--tickers", default=",".join(DEFAULT_TICKERS))
    parser.add_argument("--tf", default=",".join(DEFAULT_TFS))
    parser.add_argument("--bars", type=int, default=DEFAULT_BARS)
    parser.add_argument("--sl-pad-bps", type=float, default=DEFAULT_SL_PAD_BPS)
    parser.add_argument("--trade-bars", type=int, default=DEFAULT_MAX_BARS)
    parser.add_argument("--extension", type=int, default=60, help="bars for the open-trade test")
    parser.add_argument("--trials", type=int, default=200, help="random-entry repeats")
    parser.add_argument("--min-trades", type=int, default=30, help="below this a row is marked *")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--json", default=str(DEFAULT_JSON))
    parser.add_argument("--html", default=str(DEFAULT_HTML), help="HTML report; empty to skip")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def pct(value: float, digits: int = 0) -> str:
    return f"{value * 100:.{digits}f}%"


def render_rows(rows: list[Row], title: str) -> list[str]:
    lines = [
        f"### {title}",
        "",
        "| Условие | n | SL | TP | открыто | win (все) | средний % | E[R] |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        mark = "*" if row.small else ""
        lines.append(
            f"| {row.label}{mark} | {row.trades} | {pct(row.sl_share)} | {pct(row.tp_share)} | "
            f"{pct(row.open_share)} | {pct(row.win_all_share)} | {row.mean_pct:+.2f} | "
            f"{row.expectancy:+.2f} |"
        )
    lines.append("")
    return lines


def render_grid(cells: list[GridCell], stops: list[float | None], targets: list[float | None]) -> list[str]:
    lines = ["| Стоп | " + " | ".join(f"TP {t:g}R" if t else "без TP" for t in targets) + " |"]
    lines.append("|---" * (len(targets) + 1) + "|")
    by_key = {(cell.sl_multiple, cell.tp_multiple): cell for cell in cells}
    for stop in stops:
        label = f"{stop:g} ATR" if stop else "без стопа"
        cells_row = []
        for target in targets:
            cell = by_key.get((stop, target))
            if cell is None:
                cells_row.append("—")
            else:
                cells_row.append(f"{pct(cell.win_share)} · {cell.mean_pct:+.2f}%")
        lines.append(f"| {label} | " + " | ".join(cells_row) + " |")
    lines.append("")
    return lines


def render_inversion(rows: list[InversionRow]) -> list[str]:
    lines = [
        "### Инверсия: те же сигналы в другую сторону",
        "",
        "| Формация | n | win как есть | win зеркало | E[R] как есть | E[R] зеркало |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        mark = "*" if row.small else ""
        lines.append(
            f"| {row.label}{mark} | {row.trades} | {pct(row.win_as_is)} | "
            f"{pct(row.win_mirror)} | {row.exp_as_is:+.2f} | {row.exp_mirror:+.2f} |"
        )
    lines.append("")
    return lines


def render_timing(timing: dict[str, float | int], max_bars: int) -> list[str]:
    return [
        f"### Тайминг выходов (окно {max_bars} баров)",
        "",
        f"- закрыто по TP: {timing.get('tp', 0)}, медиана баров до TP: "
        f"{timing.get('tp_median_bars', 0)}",
        f"- закрыто по SL: {timing.get('sl', 0)}, медиана баров до SL: "
        f"{timing.get('sl_median_bars', 0)}",
        f"- SL на **следующем** баре: {pct(float(timing.get('sl_within_1', 0)))} всех SL "
        f"(вход сразу против движения)",
        f"- SL в первые 3 бара: {pct(float(timing.get('sl_within_3', 0)))}, "
        f"в первые 5: {pct(float(timing.get('sl_within_5', 0)))}",
        f"- TP в первые 5 баров: {pct(float(timing.get('tp_within_5', 0)))}, "
        f"в первые 10: {pct(float(timing.get('tp_within_10', 0)))}",
        "",
    ]


def render_baseline(
    baseline: dict[str, float | int], rows: list[Row]
) -> list[str]:
    real = next((row for row in rows if row.trades and row.label == "все сделки"), None)
    if not real:
        return []
    return [
        "### Случайные входы с той же геометрией (пол шума)",
        "",
        f"- реальные сделки: win {pct(real.win_all_share)}, E[R] {real.expectancy:+.2f}",
        f"- случайный вход: win медиана {pct(float(baseline.get('win_median', 0)))}, "
        f"полоса p10–p90 {pct(float(baseline.get('win_p10', 0)))}…"
        f"{pct(float(baseline.get('win_p90', 0)))}, "
        f"E[R] медиана {float(baseline.get('mean_pct_median', 0)):+.2f}%",
        f"- повторов: {baseline.get('trials', 0)} × {baseline.get('trades_per_trial', 0)} сделок",
        "",
    ]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    load_dotenv(ROOT / ".env")

    tickers = parse_list(args.tickers)
    timeframes = parse_timeframes(args.tf)
    figi = load_figi(INSTRUMENTS_PATH)
    missing = [ticker for ticker in tickers if ticker not in figi]
    if missing:
        raise SystemExit(f"tickers missing from config/instruments.json: {', '.join(missing)}")

    history = HistoryManager(broker=None)  # type: ignore[arg-type]
    cases: list[TradeCase] = []
    for ticker in tickers:
        for timeframe in timeframes:
            candles = prepare_candles(
                history.get_candles(figi[ticker], Timeframe(timeframe)), min_bars=1
            )[-args.bars :]
            if not candles:
                logger.warning("%s %s: no candles", ticker, timeframe)
                continue
            patterns, _ = split_non_trading(find_patterns(candles), candles)
            plans = plan_trades(
                candles,
                patterns,
                timeframe=timeframe,
                sl_pad_bps=args.sl_pad_bps,
                max_bars=args.trade_bars,
            )
            cases.extend(build_cases(candles, plans, ticker=ticker, timeframe=timeframe))
            logger.info("%s %s: %d patterns, %d plans", ticker, timeframe, len(patterns), len(plans))

    long_cases = [case for case in cases if case.plan.direction == BULL]
    logger.info("cases: %d total, %d long", len(cases), len(long_cases))

    stops: list[float | None] = [0.5, 1.0, 1.5, 2.0, 3.0, None]
    targets: list[float | None] = [1.0, 2.0, 3.0, 4.0, None]

    payload: dict[str, object] = {}
    lines: list[str] = [
        "# Аудит паттернов: почему так много SL",
        "",
        f"Тикеры: {', '.join(tickers)} · ТФ: {', '.join(timeframes)} · {args.bars} баров на срез.",
        f"Тестовые TP/SL как на странице: SL за экстремумом +{args.sl_pad_bps:g} bps, "
        f"TP ×2/×3/×4 риска (1h/4h/1d), лимит {args.trade_bars} баров.",
        "",
        "Строки с `*` — меньше порога "
        f"{args.min_trades} сделок (ADR-031), читать как намёк, а не результат.",
        "",
        "Каждый раздел отвечает на свой вопрос: матрица — что отличает SL от TP, "
        "инверсия — не перевёрнут ли сигнал, экскурсии — где стоит стоп, "
        "сетка — есть ли направленное преимущество без стопа, "
        "случайные входы — пол шума, тайминг — когда именно выбивает.",
        "",
    ]

    for direction, title in (("bull", "Лонги"), ("bear", "Шорты")):
        subset = [case for case in cases if case.plan.direction == direction]
        if not subset:
            lines += [f"## {title}", "", "Сделок нет.", ""]
            continue
        rows = audit(cases, direction, min_trades=args.min_trades)
        by_pattern = audit_patterns(cases, direction, min_trades=args.min_trades)
        excursion = summarize_excursions(cases, direction, max_bars=args.trade_bars)
        grid = exit_grid(subset, max_bars=args.trade_bars)
        fate = open_fate(subset, max_bars=args.trade_bars, extension=args.extension)
        inverted = inversion_rows(
            cases, direction, min_trades=args.min_trades, max_bars=args.trade_bars
        )
        timing = exit_timing(cases, direction, max_bars=args.trade_bars)
        baseline = random_baseline(
            cases, direction, trials=args.trials, max_bars=args.trade_bars
        )

        lines += [f"## {title} — {len(subset)} сделок", ""]
        lines += render_rows(rows, "Матрица по индикаторам")
        lines += render_rows(by_pattern, "Матрица по формациям")
        lines += render_inversion(inverted)
        lines += render_baseline(baseline, rows)
        exc_trades = int(excursion.get("trades", 0) or 0)
        reached_1 = int(excursion.get("reached_1r_first", 0) or 0)
        reached_2 = int(excursion.get("reached_2r_first", 0) or 0)
        lines += [
            "### Экскурсии (в R, окно "
            f"{args.trade_bars} баров)",
            "",
            f"- сделок: {exc_trades}",
            f"- дошли до **+1R раньше, чем до −1R**: {reached_1} "
            f"({pct(reached_1 / exc_trades if exc_trades else 0.0)})",
            f"- дошли до **+2R раньше, чем до −1R**: {reached_2} "
            f"({pct(reached_2 / exc_trades if exc_trades else 0.0)})",
            f"- MFE в R: p25 {excursion.get('mfe_p25', 0)} · медиана {excursion.get('mfe_median', 0)} "
            f"· p75 {excursion.get('mfe_p75', 0)} · p90 {excursion.get('mfe_p90', 0)}",
            f"- MAE в R: p25 {excursion.get('mae_p25', 0)} · медиана {excursion.get('mae_median', 0)} "
            f"· p75 {excursion.get('mae_p75', 0)} · p90 {excursion.get('mae_p90', 0)}",
            "",
        ]
        lines += ["### Сетка выходов (win rate · средний % на сделку)", ""]
        lines += render_grid(grid, stops, targets)
        lines += render_timing(timing, args.trade_bars)
        lines += [
            "### Сделки, не закрытые за "
            f"{args.trade_bars} баров",
            "",
            f"- открыто: {fate.get('trades', 0)}; при окне {args.extension} баров "
            f"закрылось бы {fate.get('extended', 0)} (TP {fate.get('tp', 0)}, SL {fate.get('sl', 0)}), "
            f"осталось бы {fate.get('still_open', 0)}",
            f"- средний результат этих сделок на расширенном окне: {fate.get('mean_pct', 0):+.2f}%",
            "",
        ]
        payload[direction] = {
            "trades": len(subset),
            "rows": [row.describe() for row in rows],
            "patterns": [row.describe() for row in by_pattern],
            "inversion": [row.describe() for row in inverted],
            "excursion": excursion,
            "timing": timing,
            "baseline": baseline,
            "grid": [
                {
                    "sl": cell.sl_multiple,
                    "tp": cell.tp_multiple,
                    "trades": cell.trades,
                    "win_share": round(cell.win_share, 4),
                    "mean_pct": round(cell.mean_pct, 3),
                    "mean_r": None if cell.mean_r is None else round(cell.mean_r, 3),
                }
                for cell in grid
            ],
            "open_fate": fate,
        }

    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    json_target = Path(args.json)
    json_target.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "tickers": tickers,
        "timeframes": timeframes,
        "bars": args.bars,
        "sl_pad_bps": args.sl_pad_bps,
        "trade_bars": args.trade_bars,
        "trials": args.trials,
        "directions": payload,
    }
    json_target.write_text(
        json.dumps(document, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(target)
    print(json_target)
    if args.html:
        html_target = Path(args.html)
        html_target.parent.mkdir(parents=True, exist_ok=True)
        html_target.write_text(
            render_report(document, min_trades=args.min_trades), encoding="utf-8"
        )
        print(html_target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
