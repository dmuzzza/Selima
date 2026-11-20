"""Universe quality: the exclusion rules fixed before the data was loaded.

The rules are recorded in ADR-033 item 15 and are applied mechanically, so the
ticker list of the event idea is not trimmed to whatever looks convenient after
the fact:

- (a) fewer than two events in history — one payment gives no observation;
- (b) `applied_share` below 0.6 — the calendar does not match the price, but the
  share is counted **only over events whose expected gap is at least two daily
  sigma**. A small payout drowns in noise and fails the gap match for a reason
  that has nothing to do with the calendar; counting those events would select
  the universe by dividend size, which is a separate decision and must not
  happen as a side effect;
- (c) fewer than 250 bars — sigma and the basket are not comparable with the rest.

Marks without exclusion: years the API returned no events for (`unconfirmed`, not
"no dividends"), `applied_share` between 0.6 and 0.8, a gap in the series longer
than 20 days, and daily moves above 20% — an unadjusted split or consolidation
looks like a huge move and would otherwise enter sigma as a return.

The report also prints how many tickers rule (b) could judge at all (>= 4, 1-3 and
0 events above the limit). The four-event floor is **not** a rule: it is recorded
so the open point of ADR-033 item 17 can be evaluated later on a second idea.
Gaps that sit inside the February-March 2022 exchange halt are kept in the JSON
but not printed in the report: they are the market, not the ticker.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import stdev

from src.backtest.dividends import APPLIED, NO_GAP_MATCH, ResolvedDividend
from src.market_data.models import Candle

DEFAULT_VALIDATION_PATH = Path(__file__).resolve().parents[2] / "config" / "validation.json"

DEFAULT_MIN_EVENTS = 2
DEFAULT_MIN_BARS = 250
DEFAULT_MIN_APPLIED_SHARE = 0.6
DEFAULT_EXPECTED_GAP_SIGMA_MULTIPLIER = 2.0
DEFAULT_LARGE_MOVE_PERCENT = 20.0
DEFAULT_MAX_GAP_DAYS = 20
DEFAULT_WARN_APPLIED_SHARE = 0.8

# The February-March 2022 exchange halt: trading was suspended on 2022-02-28 and
# resumed on 2022-03-24. A gap that starts and ends inside this window is the
# market, not the ticker, so the report does not list it (the JSON keeps it).
HALT_2022_START = datetime(2022, 2, 25, tzinfo=UTC)
HALT_2022_END = datetime(2022, 4, 10, tzinfo=UTC)

MEASURABLE_STATUSES = (APPLIED, NO_GAP_MATCH)


@dataclass(frozen=True)
class QualityThresholds:
    """The `evaluate.universe_quality` section of config/validation.json."""

    min_events: int
    min_bars: int
    min_applied_share: float
    expected_gap_sigma_multiplier: float
    large_move_percent: float
    max_gap_days: int
    warn_applied_share: float
    version: str
    source: str

    def describe(self) -> dict:
        return {
            "min_events": self.min_events,
            "min_bars": self.min_bars,
            "min_applied_share": self.min_applied_share,
            "expected_gap_sigma_multiplier": self.expected_gap_sigma_multiplier,
            "large_move_percent": self.large_move_percent,
            "max_gap_days": self.max_gap_days,
            "warn_applied_share": self.warn_applied_share,
            "thresholds": f"{self.version}+{self.source}",
        }


def load_quality_thresholds(path: Path | str = DEFAULT_VALIDATION_PATH) -> QualityThresholds:
    """Read the rules; they are never passed as CLI flags.

    A threshold typed on the command line drifts towards a convenient value, and
    an exclusion decided that way cannot be reproduced from the repository.
    """
    resolved = Path(path)
    payload = json.loads(resolved.read_bytes())
    section = (payload.get("evaluate") or {}).get("universe_quality")
    if not isinstance(section, dict):
        raise ValueError(f"{resolved}: missing 'evaluate.universe_quality' section")

    thresholds = QualityThresholds(
        min_events=int(section.get("min_events", DEFAULT_MIN_EVENTS)),
        min_bars=int(section.get("min_bars", DEFAULT_MIN_BARS)),
        min_applied_share=float(section.get("min_applied_share", DEFAULT_MIN_APPLIED_SHARE)),
        expected_gap_sigma_multiplier=float(
            section.get("expected_gap_sigma_multiplier", DEFAULT_EXPECTED_GAP_SIGMA_MULTIPLIER)
        ),
        large_move_percent=float(section.get("large_move_percent", DEFAULT_LARGE_MOVE_PERCENT)),
        max_gap_days=int(section.get("max_gap_days", DEFAULT_MAX_GAP_DAYS)),
        warn_applied_share=float(section.get("warn_applied_share", DEFAULT_WARN_APPLIED_SHARE)),
        version=str(payload.get("version", "")),
        source=str(resolved.name),
    )
    if thresholds.min_events < 0:
        raise ValueError("min_events must be >= 0")
    if thresholds.min_bars < 1:
        raise ValueError("min_bars must be >= 1")
    if not 0.0 < thresholds.min_applied_share <= 1.0:
        raise ValueError("min_applied_share must be in (0, 1]")
    if thresholds.expected_gap_sigma_multiplier <= 0:
        raise ValueError("expected_gap_sigma_multiplier must be positive")
    if thresholds.large_move_percent <= 0:
        raise ValueError("large_move_percent must be positive")
    if thresholds.max_gap_days < 1:
        raise ValueError("max_gap_days must be >= 1")
    return thresholds


def ordered(candles: Sequence[Candle]) -> list[Candle]:
    return sorted(candles, key=lambda candle: candle.open_time)


def daily_sigma_percent(candles: Sequence[Candle]) -> float | None:
    """Standard deviation of close-to-close daily returns, in percent."""
    series = ordered(candles)
    returns = [
        (later.close / earlier.close - 1.0) * 100.0
        for earlier, later in zip(series, series[1:], strict=False)
        if earlier.close > 0
    ]
    return stdev(returns) if len(returns) >= 2 else None


SPLIT_RATIOS = (0.5, 1 / 3, 0.25, 0.2, 0.1, 2.0, 3.0, 4.0, 5.0, 10.0)
SPLIT_TOLERANCE = 0.05


def split_like_ratio(value: float) -> float | None:
    """The simple ratio a move looks like, or None.

    A split or a consolidation replaces the price with a simple fraction or
    multiple of itself, so an open that lands within 5% of `prev_close / 2`,
    `prev_close / 10`, `prev_close * 3` and so on is a corporate action rather
    than a market move. The tolerance is wide because the price keeps moving
    between the previous close and the new open.
    """
    if value <= 0:
        return None
    for ratio in SPLIT_RATIOS:
        if abs(value / ratio - 1.0) < SPLIT_TOLERANCE:
            return ratio
    return None


@dataclass(frozen=True)
class LargeMove:
    """A daily move above the threshold; a split looks exactly like this."""

    open_time: datetime
    percent: float
    kind: str  # "gap" (open vs previous close) or "close_to_close"
    ratio: float | None = None

    @property
    def split_like(self) -> bool:
        return self.ratio is not None

    def describe(self) -> dict:
        return {
            "open_time": self.open_time.isoformat(),
            "percent": round(self.percent, 2),
            "kind": self.kind,
            "ratio": round(self.ratio, 4) if self.ratio is not None else None,
            "split_like": self.split_like,
        }


def large_moves(candles: Sequence[Candle], threshold_percent: float) -> list[LargeMove]:
    """Overnight gaps and close-to-close moves above the threshold.

    Both are reported because a split moves the open away from the previous close
    and the close away from the previous close; one of the two can be small by
    coincidence, and the pair makes the cause visible. A move that lands on a
    simple ratio of the previous close is flagged as split-like: the series are
    not adjusted, so such a bar enters sigma as a real return.
    """
    if threshold_percent <= 0:
        raise ValueError("threshold_percent must be positive")
    series = ordered(candles)
    moves: list[LargeMove] = []
    for earlier, later in zip(series, series[1:], strict=False):
        if earlier.close <= 0:
            continue
        gap = (later.open - earlier.close) / earlier.close * 100.0
        close_to_close = (later.close - earlier.close) / earlier.close * 100.0
        ratio = split_like_ratio(later.open / earlier.close)
        if abs(gap) > threshold_percent:
            moves.append(LargeMove(later.open_time, gap, "gap", ratio))
        if abs(close_to_close) > threshold_percent:
            moves.append(LargeMove(later.open_time, close_to_close, "close_to_close"))
    return moves


def series_gaps(candles: Sequence[Candle]) -> list[tuple[int, datetime, datetime]]:
    """Calendar-day distance between neighbouring bars, longest first."""
    series = ordered(candles)
    gaps = [
        ((later.open_time - earlier.open_time).days, earlier.open_time, later.open_time)
        for earlier, later in zip(series, series[1:], strict=False)
    ]
    return sorted(gaps, reverse=True)


def inside_2022_halt(start: datetime, end: datetime) -> bool:
    """True when a gap sits inside the February-March 2022 exchange halt."""
    return start >= HALT_2022_START and end <= HALT_2022_END


@dataclass(frozen=True)
class TickerQuality:
    """What the rules need to know about one ticker."""

    ticker: str
    bars: int
    first: datetime | None
    last: datetime | None
    zero_volume_share: float
    max_gap_days: int
    gaps_over_limit: int
    max_gap_outside_halt_days: int
    gaps_outside_halt_over_limit: int
    large_moves: tuple[LargeMove, ...]
    daily_sigma_percent: float | None
    events_total: int
    events_in_history: int
    applied: int
    no_gap_match: int
    out_of_history: int
    future: int
    not_paid: int
    eligible: int
    applied_in_eligible: int
    applied_share: float | None
    unconfirmed_years: tuple[int, ...]
    reasons: tuple[str, ...] = field(default_factory=tuple)
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def excluded(self) -> bool:
        return bool(self.reasons)

    def describe(self) -> dict:
        return {
            "ticker": self.ticker,
            "bars": self.bars,
            "first": self.first.date().isoformat() if self.first else None,
            "last": self.last.date().isoformat() if self.last else None,
            "zero_volume_share": round(self.zero_volume_share, 4),
            "max_gap_days": self.max_gap_days,
            "gaps_over_limit": self.gaps_over_limit,
            "max_gap_outside_halt_days": self.max_gap_outside_halt_days,
            "gaps_outside_halt_over_limit": self.gaps_outside_halt_over_limit,
            "large_moves": [move.describe() for move in self.large_moves],
            "daily_sigma_percent": (
                round(self.daily_sigma_percent, 3)
                if self.daily_sigma_percent is not None
                else None
            ),
            "events_total": self.events_total,
            "events_in_history": self.events_in_history,
            "applied": self.applied,
            "no_gap_match": self.no_gap_match,
            "out_of_history": self.out_of_history,
            "future": self.future,
            "not_paid": self.not_paid,
            "eligible": self.eligible,
            "applied_in_eligible": self.applied_in_eligible,
            "applied_share": (
                round(self.applied_share, 4) if self.applied_share is not None else None
            ),
            "unconfirmed_years": list(self.unconfirmed_years),
            "excluded": self.excluded,
            "reasons": list(self.reasons),
            "notes": list(self.notes),
        }


def assess_ticker(
    ticker: str,
    candles: Sequence[Candle],
    resolved: Sequence[ResolvedDividend],
    thresholds: QualityThresholds,
) -> TickerQuality:
    """Apply rules (a)-(c) to one ticker and collect the marks."""
    series = ordered(candles)
    sigma = daily_sigma_percent(series)
    events = [item for item in resolved if item.ticker.upper() == ticker.upper()]

    measurable = [item for item in events if item.status in MEASURABLE_STATUSES]
    applied = [item for item in measurable if item.status == APPLIED]
    no_gap_match = [item for item in measurable if item.status == NO_GAP_MATCH]

    # Rule (b) counts only events whose expected gap stands out of the noise.
    limit = thresholds.expected_gap_sigma_multiplier * sigma if sigma is not None else None
    eligible = [
        item
        for item in measurable
        if limit is not None
        and item.expected_gap_percent is not None
        and item.expected_gap_percent >= limit
    ]
    applied_in_eligible = [item for item in eligible if item.status == APPLIED]
    applied_share = len(applied_in_eligible) / len(eligible) if eligible else None

    gaps = series_gaps(series)
    max_gap = gaps[0][0] if gaps else 0
    gaps_over = sum(1 for days, _, _ in gaps if days > thresholds.max_gap_days)
    outside_halt = [gap for gap in gaps if not inside_2022_halt(gap[1], gap[2])]
    max_gap_outside = outside_halt[0][0] if outside_halt else 0
    gaps_outside_over = sum(
        1 for days, _, _ in outside_halt if days > thresholds.max_gap_days
    )
    zero_volume = sum(1 for candle in series if not candle.volume or candle.volume <= 0)
    moves = large_moves(series, thresholds.large_move_percent)

    with_events = {item.last_buy_date.year for item in events}
    years = sorted({candle.open_time.year for candle in series})
    unconfirmed = tuple(year for year in years if year not in with_events)

    reasons: list[str] = []
    notes: list[str] = []

    if len(measurable) < thresholds.min_events:
        reasons.append(f"(a) {len(measurable)} event(s) in history < {thresholds.min_events}")
    if len(series) < thresholds.min_bars:
        reasons.append(f"(c) {len(series)} bars < {thresholds.min_bars}")
    if applied_share is not None and applied_share < thresholds.min_applied_share:
        reasons.append(
            f"(b) applied_share {applied_share:.2f} < {thresholds.min_applied_share:g} "
            f"({len(applied_in_eligible)}/{len(eligible)} events above "
            f"{thresholds.expected_gap_sigma_multiplier:g} sigma)"
        )
    elif applied_share is None:
        notes.append(
            "(b) not applicable: no event reaches "
            f"{thresholds.expected_gap_sigma_multiplier:g} daily sigma"
        )
    elif applied_share < thresholds.warn_applied_share:
        notes.append(
            f"(b) applied_share {applied_share:.2f} is between "
            f"{thresholds.min_applied_share:g} and {thresholds.warn_applied_share:g}"
        )

    if max_gap_outside > thresholds.max_gap_days:
        notes.append(
            f"series gap {max_gap_outside} days > {thresholds.max_gap_days} "
            f"({gaps_outside_over} such gap(s))"
        )
    if unconfirmed:
        notes.append("unconfirmed years: " + ", ".join(str(year) for year in unconfirmed))
    if moves:
        notes.append(
            f"{len(moves)} daily move(s) above {thresholds.large_move_percent:g}% "
            "(unadjusted split or a real shock - check before trusting sigma)"
        )
    split_like = [move for move in moves if move.split_like]
    if split_like:
        first = split_like[0]
        notes.append(
            f"split-like move on {first.open_time.date()} "
            f"(x{first.ratio:.4g} of the previous close): the series is not adjusted, "
            "so this bar enters sigma as a return"
        )

    return TickerQuality(
        ticker=ticker.upper(),
        bars=len(series),
        first=series[0].open_time if series else None,
        last=series[-1].open_time if series else None,
        zero_volume_share=(zero_volume / len(series) if series else 0.0),
        max_gap_days=max_gap,
        gaps_over_limit=gaps_over,
        max_gap_outside_halt_days=max_gap_outside,
        gaps_outside_halt_over_limit=gaps_outside_over,
        large_moves=tuple(moves),
        daily_sigma_percent=sigma,
        events_total=len(events),
        events_in_history=len(measurable),
        applied=len(applied),
        no_gap_match=len(no_gap_match),
        out_of_history=sum(1 for item in events if item.status == "out_of_history"),
        future=sum(1 for item in events if item.status == "future"),
        not_paid=sum(1 for item in events if item.status == "not_paid"),
        eligible=len(eligible),
        applied_in_eligible=len(applied_in_eligible),
        applied_share=applied_share,
        unconfirmed_years=unconfirmed,
        reasons=tuple(reasons),
        notes=tuple(notes),
    )


@dataclass(frozen=True)
class UniverseQuality:
    """All tickers with their marks, and the split into kept and excluded."""

    tickers: tuple[TickerQuality, ...]
    thresholds: QualityThresholds

    @property
    def kept(self) -> tuple[str, ...]:
        return tuple(item.ticker for item in self.tickers if not item.excluded)

    @property
    def excluded(self) -> tuple[TickerQuality, ...]:
        return tuple(item for item in self.tickers if item.excluded)

    def checkable_split(self) -> dict[str, int]:
        """How many tickers rule (b) could judge: >= 4, 1-3 and 0 eligible events.

        The four-event floor is not a rule — it is recorded for the open point of
        ADR-033 item 17, so a later idea can show what the floor would have changed.
        """
        at_least_four = sum(1 for item in self.tickers if item.eligible >= 4)
        one_to_three = sum(1 for item in self.tickers if 1 <= item.eligible <= 3)
        none = sum(1 for item in self.tickers if item.eligible == 0)
        return {"at_least_4": at_least_four, "one_to_three": one_to_three, "none": none}

    def halt_only_gaps(self) -> int:
        """Tickers whose only gap above the limit sits inside the 2022 halt.

        The halt is the market, not the ticker, so the report does not list those
        gaps per ticker; the JSON keeps the raw `max_gap_days` for every one.
        """
        return sum(
            1
            for item in self.tickers
            if item.gaps_over_limit and not item.gaps_outside_halt_over_limit
        )

    def describe(self) -> dict:
        return {
            "thresholds": self.thresholds.describe(),
            "universe": len(self.tickers),
            "kept": len(self.kept),
            "checkable": self.checkable_split(),
            "gaps_inside_2022_halt": self.halt_only_gaps(),
            "excluded": [
                {"ticker": item.ticker, "reasons": list(item.reasons)}
                for item in self.excluded
            ],
            "tickers": [item.describe() for item in self.tickers],
        }


def assess_universe(
    candles_by_ticker: Mapping[str, Sequence[Candle]],
    resolved: Sequence[ResolvedDividend],
    thresholds: QualityThresholds,
) -> UniverseQuality:
    """Assess every ticker of the mapping; the order of the input is kept."""
    by_ticker: dict[str, list[ResolvedDividend]] = {}
    for item in resolved:
        by_ticker.setdefault(item.ticker.upper(), []).append(item)

    tickers = [
        assess_ticker(ticker, candles, by_ticker.get(ticker.upper(), ()), thresholds)
        for ticker, candles in candles_by_ticker.items()
    ]
    return UniverseQuality(tickers=tuple(tickers), thresholds=thresholds)


def render_markdown(report: UniverseQuality, *, universe_sha: str = "") -> str:
    """Report in Markdown: rules first, then the per-ticker table and the marks."""
    thresholds = report.thresholds
    lines: list[str] = []
    lines.append("# Universe quality")
    lines.append("")
    lines.append(
        "NOT A VERDICT — this report applies the exclusion rules fixed in ADR-033 "
        "item 15 before any result is measured."
    )
    lines.append("")
    if universe_sha:
        lines.append(f"- universe sha256: `{universe_sha}`")
    lines.append(
        f"- thresholds: `{thresholds.version}` "
        f"(min_events {thresholds.min_events}, min_bars {thresholds.min_bars}, "
        f"min_applied_share {thresholds.min_applied_share:g}, "
        f"expected gap >= {thresholds.expected_gap_sigma_multiplier:g} daily sigma, "
        f"large move {thresholds.large_move_percent:g}%, "
        f"series gap {thresholds.max_gap_days} days)"
    )
    lines.append(
        f"- tickers: {len(report.tickers)}, kept {len(report.kept)}, "
        f"excluded {len(report.excluded)}"
    )
    lines.append("")
    lines.append(
        "Rules: (a) fewer than two events in history; (b) `applied_share` below "
        f"{thresholds.min_applied_share:g} counted only over events whose expected gap "
        f"is at least {thresholds.expected_gap_sigma_multiplier:g} daily sigma; "
        f"(c) fewer than {thresholds.min_bars} bars."
    )
    lines.append("")
    split = report.checkable_split()
    lines.append(
        f"- rule (b) could be judged on {split['at_least_4']} ticker(s) with >= 4 "
        f"eligible events, {split['one_to_three']} with 1-3 and {split['none']} with "
        "none. The 4-event floor is NOT a rule: it is recorded for the open point of "
        "ADR-033 item 17."
    )
    halt_only = report.halt_only_gaps()
    if halt_only:
        lines.append(
            f"- series gaps above {thresholds.max_gap_days} days: {halt_only} ticker(s) "
            "have them only inside the February-March 2022 exchange halt - kept in the "
            "JSON, not listed below."
        )
    lines.append("")
    lines.append("## Tickers")
    lines.append("")
    lines.append(
        "| Ticker | Bars | First | Last | σ day, % | Events | In hist. | Applied | "
        "No match | Eligible | Applied share | Max gap, d | Big moves | Verdict |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for item in report.tickers:
        sigma = f"{item.daily_sigma_percent:.2f}" if item.daily_sigma_percent else "n/a"
        share = f"{item.applied_share:.2f}" if item.applied_share is not None else "n/a"
        verdict = "excluded" if item.excluded else "kept"
        lines.append(
            f"| {item.ticker} | {item.bars} | "
            f"{item.first.date() if item.first else '-'} | "
            f"{item.last.date() if item.last else '-'} | {sigma} | {item.events_total} | "
            f"{item.events_in_history} | {item.applied} | {item.no_gap_match} | "
            f"{item.eligible} | {share} | {item.max_gap_days} | "
            f"{len(item.large_moves)} | {verdict} |"
        )
    lines.append("")
    lines.append("## Exclusions")
    lines.append("")
    if report.excluded:
        for item in report.excluded:
            lines.append(f"- **{item.ticker}**: " + "; ".join(item.reasons))
    else:
        lines.append("- none")
    lines.append("")
    lines.append("## Marks")
    lines.append("")
    marked = [item for item in report.tickers if item.notes]
    if marked:
        for item in marked:
            lines.append(f"- **{item.ticker}**: " + "; ".join(item.notes))
    else:
        lines.append("- none")
    lines.append("")
    lines.append("## Daily moves above the threshold")
    lines.append("")
    lines.append(
        "Candles are not adjusted for splits or dividends: a split shows up here as "
        "a move of tens of percent and would enter sigma as a return. The list is a "
        "check, not an adjustment — the series are used as stored. A move marked "
        "`split-like` lands on a simple ratio of the previous close (÷2, ÷10, ×3 …)."
    )
    lines.append("")
    big = [item for item in report.tickers if item.large_moves]
    if big:
        for item in big:
            moves = ", ".join(
                f"{move.open_time.date()} {move.percent:+.1f}% ({move.kind}"
                + (f", split-like ÷{1 / move.ratio:.4g}" if move.ratio and move.ratio < 1
                   else f", split-like ×{move.ratio:.4g}" if move.ratio else "")
                + ")"
                for move in item.large_moves[:6]
            )
            more = "" if len(item.large_moves) <= 6 else f" … {len(item.large_moves) - 6} more"
            lines.append(f"- **{item.ticker}**: {moves}{more}")
    else:
        lines.append("- none")
    lines.append("")
    splits = [
        (item.ticker, move)
        for item in report.tickers
        for move in item.large_moves
        if move.split_like
    ]
    if splits:
        lines.append("### Split-like")
        lines.append("")
        for ticker, move in splits:
            lines.append(
                f"- **{ticker}** {move.open_time.date()}: open is "
                f"{move.ratio:.4g}× the previous close ({move.percent:+.1f}%). "
                "Not corrected: recorded here so the effect on sigma is known."
            )
        lines.append("")
    return "\n".join(lines)


def universe_payload(
    base: Mapping[str, object],
    kept: Sequence[str],
    excluded: Sequence[TickerQuality],
    *,
    sha256: str,
    today: date,
    thresholds: QualityThresholds,
) -> dict:
    """The next universe file: the kept list, its digest and why the rest is out.

    The rule text is carried over unchanged — it was fixed before the run — and the
    exclusions are written next to the list, so a reader of the file sees both the
    list and the reason it shrank.
    """
    payload = dict(base)
    version = str(base.get("version", "1"))
    payload["version"] = str(int(version) + 1) if version.isdigit() else "2"
    payload["created"] = today.isoformat()
    payload["tickers"] = list(kept)
    payload["sha256"] = sha256
    payload["quality"] = {
        "thresholds": thresholds.describe(),
        "excluded": [
            {"ticker": item.ticker, "reasons": list(item.reasons)} for item in excluded
        ],
    }
    return payload
