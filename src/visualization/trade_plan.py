"""Test TP/SL for every candlestick pattern on the situation snapshot (ADR-047).

The snapshot shows formations for the eye, not a strategy: no costs, no sizing,
no verdict. To read a formation as a trade, each one gets a plan:

- entry at the `open` of the bar after the trigger bar (the backtest convention,
  ADR-012), so the level is known at signal time;
- stop beyond the pattern: the lowest `low` of its bars minus a pad for a long,
  the highest `high` plus a pad for a short;
- take profit at `entry +/- mult * risk`, `risk = |entry - stop|` from the entry
  price, with `mult` 2 on 1h, 3 on 4h and 4 on 1d;
- the first exit wins: the stop is checked before the take profit inside one
  bar, because the intra-bar order is unknown (ADR-012);
- the walk is capped at `max_bars` bars after the entry; the cap is a display
  limit, not a rule, and the report marks such a trade as `open`.

The module is pure: no database, no network, no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from src.market_data.models import Candle
from src.visualization.patterns import BEAR, BULL, Pattern

TP = "TP"
SL = "SL"
OPEN = "open"
NO_ENTRY = "no_entry"

#: Take-profit multiple of the risk, per timeframe.
DEFAULT_MULTIPLIERS: dict[str, float] = {"1h": 2.0, "4h": 3.0, "1d": 4.0}
FALLBACK_MULTIPLIER = 3.0
#: Stop pad in bps of the pattern extreme: "slightly beyond" without a tick size.
DEFAULT_SL_PAD_BPS = 10.0
#: Bars after the entry the trade may stay open; a display limit, not a rule.
DEFAULT_MAX_BARS = 30


@dataclass(frozen=True)
class TradePlan:
    """One pattern read as a trade: levels, the exit found and its result."""

    name: str
    direction: str
    signal_index: int
    entry_index: int | None
    entry_price: float | None
    stop: float
    take: float | None
    exit_index: int | None
    exit_price: float | None
    exit_kind: str
    bars_held: int | None
    days: float | None
    result_pct: float | None
    result_r: float | None

    @property
    def closed(self) -> bool:
        """A trade with a realised exit, not `open` and not `no_entry`."""
        return self.exit_kind in (TP, SL)

    @property
    def won(self) -> bool:
        return self.closed and (self.result_pct or 0.0) > 0.0

    def describe(self) -> dict:
        return {
            "n": self.name,
            "d": self.direction,
            "si": self.signal_index,
            "ei": self.entry_index,
            "ep": self.entry_price,
            "sl": self.stop,
            "tp": self.take,
            "xi": self.exit_index,
            "xp": self.exit_price,
            "xk": self.exit_kind,
            "bars": self.bars_held,
            "days": self.days,
            "rp": self.result_pct,
            "rr": self.result_r,
        }


def multiplier_for(timeframe: str, multipliers: dict[str, float] | None = None) -> float:
    """Take-profit multiple for a timeframe; an unknown one falls back to 3."""
    table = multipliers or DEFAULT_MULTIPLIERS
    return table.get(timeframe, FALLBACK_MULTIPLIER)


def plan_trades(
    candles: Sequence[Candle],
    patterns: Sequence[Pattern],
    *,
    timeframe: str = "1h",
    sl_pad_bps: float = DEFAULT_SL_PAD_BPS,
    max_bars: int = DEFAULT_MAX_BARS,
    multipliers: dict[str, float] | None = None,
) -> list[TradePlan]:
    """One plan per directional pattern; neutral formations get no trade.

    A formation without a bar after the trigger gets `no_entry`: the snapshot
    still shows the shape, but there is nothing to enter on.
    """
    if max_bars < 1:
        raise ValueError("max_bars must be >= 1")
    if sl_pad_bps < 0:
        raise ValueError("sl_pad_bps must be >= 0")
    multiple = multiplier_for(timeframe, multipliers)
    last = len(candles) - 1
    plans: list[TradePlan] = []

    for pattern in patterns:
        if pattern.direction not in (BULL, BEAR):
            continue
        long = pattern.direction == BULL
        bars = [candles[index] for index in pattern.indexes]
        extreme = min(bar.low for bar in bars) if long else max(bar.high for bar in bars)
        pad = extreme * sl_pad_bps / 10_000.0
        stop = extreme - pad if long else extreme + pad
        signal_index = pattern.end

        if signal_index >= last:
            plans.append(
                TradePlan(
                    name=pattern.name,
                    direction=pattern.direction,
                    signal_index=signal_index,
                    entry_index=None,
                    entry_price=None,
                    stop=round(stop, 4),
                    take=None,
                    exit_index=None,
                    exit_price=None,
                    exit_kind=NO_ENTRY,
                    bars_held=None,
                    days=None,
                    result_pct=None,
                    result_r=None,
                )
            )
            continue

        entry_index = signal_index + 1
        entry = candles[entry_index].open
        risk = abs(entry - stop)
        if risk <= 0:
            # A zero risk means the entry already sits at the stop: no plan.
            continue
        take = entry + multiple * risk if long else entry - multiple * risk
        exit_index, exit_price, exit_kind = walk_exit(
            candles, entry_index, stop, take, long, max_bars
        )
        result_pct = result_r = None
        days = bars_held = None
        if exit_index is not None and exit_price is not None:
            sign = 1.0 if long else -1.0
            result_pct = (exit_price - entry) / entry * 100.0 * sign
            result_r = (exit_price - entry) / risk * sign
            bars_held = exit_index - entry_index
            days = (
                candles[exit_index].open_time - candles[entry_index].open_time
            ).total_seconds() / 86_400.0

        plans.append(
            TradePlan(
                name=pattern.name,
                direction=pattern.direction,
                signal_index=signal_index,
                entry_index=entry_index,
                entry_price=round(entry, 4),
                stop=round(stop, 4),
                take=round(take, 4),
                exit_index=exit_index,
                exit_price=round(exit_price, 4) if exit_price is not None else None,
                exit_kind=exit_kind,
                bars_held=bars_held,
                days=round(days, 2) if days is not None else None,
                result_pct=round(result_pct, 2) if result_pct is not None else None,
                result_r=round(result_r, 2) if result_r is not None else None,
            )
        )
    return plans


def walk_exit(
    candles: Sequence[Candle],
    entry_index: int,
    stop: float | None,
    take: float | None,
    long: bool,
    max_bars: int,
) -> tuple[int, float, str]:
    """First stop or take profit within `max_bars` bars; the stop wins a tie.

    `stop` or `take` may be `None`: the audit grid walks the same entries with
    a stop only, with a target only, or with neither (a time exit), and the
    caller must not duplicate this loop. Without either level the result is the
    close of the last bar in the window, marked `open`.
    """
    last = min(len(candles) - 1, entry_index + max_bars)
    for index in range(entry_index + 1, last + 1):
        candle = candles[index]
        if long:
            if stop is not None and candle.low <= stop:
                return index, stop, SL
            if take is not None and candle.high >= take:
                return index, take, TP
        else:
            if stop is not None and candle.high >= stop:
                return index, stop, SL
            if take is not None and candle.low <= take:
                return index, take, TP
    return last, candles[last].close, OPEN


def summarize_trades(plans: Sequence[TradePlan]) -> dict[str, float | int]:
    """Counts for the page header: plans, closed trades, wins and win rate."""
    closed = [plan for plan in plans if plan.closed]
    wins = sum(1 for plan in closed if plan.won)
    results = [plan.result_pct for plan in closed if plan.result_pct is not None]
    return {
        "trades": len(plans),
        "closed": len(closed),
        "wins": wins,
        "win_rate": round(wins / len(closed) * 100.0, 1) if closed else 0.0,
        "avg_pct": round(sum(results) / len(results), 2) if results else 0.0,
    }
