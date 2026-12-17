"""Screening audit of candlestick pattern trades (ADR-048).

Why are so many trades stopped? Six measurements on the same trade set:

- a condition matrix: the share of SL and TP split by volume, trend, MACD and
  volatility at the signal bar, long and short separately;
- a formation matrix: the same split by pattern name;
- excursions: how far a trade went in its favour and against it before the
  exit, in R. This separates "the stop sits inside the noise" from "the price
  went the wrong way";
- an exit grid: the same entries with ATR-based stops and several targets, plus
  a time exit with neither stop nor target — the directional edge of a
  formation without the stop interfering;
- inversion: every signal traded the other way with mirrored levels. If the
  mirrored trade is clearly better, the formation marks the wrong side;
- random entries with the same geometry: the noise floor. A win rate that does
  not beat it is not an edge, whatever the matrix rows say.

Screening only: a filter found here is a new hypothesis and needs a journal
slot (ADR-029). Nothing here is a verdict (ADR-023).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import mean

from src.market_data.models import Candle
from src.visualization.adaptive_ma import ema
from src.visualization.patterns import BEAR, BULL, atr, sma
from src.visualization.trade_plan import (
    DEFAULT_MAX_BARS,
    OPEN,
    SL,
    TP,
    TradePlan,
    walk_exit,
)

#: Bars of history the volume averages look back on.
VOLUME_WINDOWS = (30, 60, 90)
#: A "loud" bar is this many times the average volume.
VOLUME_SURGE = 1.5
ATR_PERIOD = 14
TREND_SMA = 20
TREND_LOOKBACK = 5


# ── indicators ─────────────────────────────────────────────────────────────


def macd(
    values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float | None], list[float | None]]:
    """MACD line and its signal line; `None` while the averages warm up."""
    fast_line = ema(values, fast)
    slow_line = ema(values, slow)
    line: list[float | None] = [
        None if left is None or right is None else left - right
        for left, right in zip(fast_line, slow_line, strict=False)
    ]
    start = next((index for index, value in enumerate(line) if value is not None), None)
    if start is None:
        return line, [None] * len(values)
    tail = [value for value in line[start:] if value is not None]
    return line, [None] * start + ema(tail, signal)


def _volume_ratio(volumes: Sequence[float], index: int, window: int) -> float | None:
    """Signal volume over the mean of the `window` bars before it.

    The signal bar itself is excluded: including it would drag the average
    towards the very value being tested.
    """
    if index < window:
        return None
    average = sum(volumes[index - window : index]) / window
    if average <= 0:
        return None
    return volumes[index] / average


@dataclass(frozen=True)
class Features:
    """Everything the audit reads about one bar; `None` means too little history."""

    volume: int
    volume_ratio_30: float | None
    volume_ratio_60: float | None
    volume_ratio_90: float | None
    close: float
    close_prev_5: float | None
    ema100: float | None
    ema200: float | None
    sma20: float | None
    macd_line: float | None
    macd_signal: float | None
    macd_hist: float | None
    macd_hist_prev: float | None
    atr: float | None
    body: float
    span: float
    bull_bar: bool


def bar_features(candles: Sequence[Candle]) -> list[Features]:
    """Indicator values of every bar; one pass over the slice."""
    closes = [candle.close for candle in candles]
    volumes = [float(candle.volume) for candle in candles]
    line100 = ema(closes, 100)
    line200 = ema(closes, 200)
    line20 = sma(closes, TREND_SMA)
    atr_values = atr(candles, ATR_PERIOD)
    macd_line, macd_signal = macd(closes)

    out: list[Features] = []
    for index, candle in enumerate(candles):
        hist = None
        if macd_line[index] is not None and macd_signal[index] is not None:
            hist = macd_line[index] - macd_signal[index]  # type: ignore[operator]
        prev_hist = None
        if index >= 1:
            prev_line, prev_signal = macd_line[index - 1], macd_signal[index - 1]
            if prev_line is not None and prev_signal is not None:
                prev_hist = prev_line - prev_signal
        out.append(
            Features(
                volume=candle.volume,
                volume_ratio_30=_volume_ratio(volumes, index, 30),
                volume_ratio_60=_volume_ratio(volumes, index, 60),
                volume_ratio_90=_volume_ratio(volumes, index, 90),
                close=candle.close,
                close_prev_5=closes[index - TREND_LOOKBACK] if index >= TREND_LOOKBACK else None,
                ema100=line100[index],
                ema200=line200[index],
                sma20=line20[index],
                macd_line=macd_line[index],
                macd_signal=macd_signal[index],
                macd_hist=hist,
                macd_hist_prev=prev_hist,
                atr=atr_values[index],
                body=abs(candle.close - candle.open),
                span=candle.high - candle.low,
                bull_bar=candle.close >= candle.open,
            )
        )
    return out


# ── conditions ─────────────────────────────────────────────────────────────


def _risk(plan: TradePlan) -> float | None:
    if plan.entry_price is None:
        return None
    return abs(plan.entry_price - plan.stop)


def _risk_atr(plan: TradePlan, feature: Features) -> float | None:
    risk = _risk(plan)
    if risk is None or not feature.atr:
        return None
    return risk / feature.atr


def _ratio_at_least(ratio: float | None, level: float) -> bool:
    return ratio is not None and ratio >= level


def _above(value: float | None, reference: float | None) -> bool:
    return value is not None and reference is not None and value > reference


def _below(value: float | None, reference: float | None) -> bool:
    return value is not None and reference is not None and value < reference


@dataclass(frozen=True)
class Condition:
    """One row of the matrix: a label and a test on the signal bar."""

    key: str
    label: str
    test: Callable[[Features, TradePlan], bool]


def _risk_band(plan: TradePlan, feature: Features, low: float, high: float) -> bool:
    ratio = _risk_atr(plan, feature)
    return ratio is not None and low <= ratio < high


def _body_at_least(feature: Features, level: float) -> bool:
    return feature.atr is not None and feature.body >= level * feature.atr


def _body_below(feature: Features, level: float) -> bool:
    return feature.atr is not None and feature.body < level * feature.atr


def _span_at_least(feature: Features, level: float) -> bool:
    return feature.atr is not None and feature.span >= level * feature.atr


def _span_below(feature: Features, level: float) -> bool:
    return feature.atr is not None and feature.span < level * feature.atr


def _trend(feature: Features, direction: str) -> bool:
    if feature.sma20 is None or feature.close_prev_5 is None:
        return False
    if direction == "up":
        return feature.close > feature.sma20 and feature.close > feature.close_prev_5
    if direction == "down":
        return feature.close < feature.sma20 and feature.close < feature.close_prev_5
    return False


CONDITIONS: tuple[Condition, ...] = (
    # volume against the average of the previous bars
    Condition("vol30", "объём ≥ среднего за 30", lambda f, p: _ratio_at_least(f.volume_ratio_30, 1.0)),
    Condition("vol60", "объём ≥ среднего за 60", lambda f, p: _ratio_at_least(f.volume_ratio_60, 1.0)),
    Condition("vol90", "объём ≥ среднего за 90", lambda f, p: _ratio_at_least(f.volume_ratio_90, 1.0)),
    Condition(
        "vol30x", "объём ≥ 1.5× за 30", lambda f, p: _ratio_at_least(f.volume_ratio_30, VOLUME_SURGE)
    ),
    Condition(
        "vol60x", "объём ≥ 1.5× за 60", lambda f, p: _ratio_at_least(f.volume_ratio_60, VOLUME_SURGE)
    ),
    Condition(
        "vol90x", "объём ≥ 1.5× за 90", lambda f, p: _ratio_at_least(f.volume_ratio_90, VOLUME_SURGE)
    ),
    Condition("vol30l", "объём < среднего за 30", lambda f, p: f.volume_ratio_30 is not None and f.volume_ratio_30 < 1.0),
    # price against the trend averages
    Condition("ema100up", "цена выше EMA 100", lambda f, p: _above(f.close, f.ema100)),
    Condition("ema100dn", "цена ниже EMA 100", lambda f, p: _below(f.close, f.ema100)),
    Condition("ema200up", "цена выше EMA 200", lambda f, p: _above(f.close, f.ema200)),
    Condition("ema200dn", "цена ниже EMA 200", lambda f, p: _below(f.close, f.ema200)),
    Condition("ema100gt200", "EMA 100 выше EMA 200", lambda f, p: _above(f.ema100, f.ema200)),
    Condition("ema100lt200", "EMA 100 ниже EMA 200", lambda f, p: _below(f.ema100, f.ema200)),
    # MACD
    Condition("histpos", "MACD hist > 0", lambda f, p: f.macd_hist is not None and f.macd_hist > 0),
    Condition("histneg", "MACD hist < 0", lambda f, p: f.macd_hist is not None and f.macd_hist < 0),
    Condition(
        "histup",
        "MACD hist растёт",
        lambda f, p: f.macd_hist is not None
        and f.macd_hist_prev is not None
        and f.macd_hist > f.macd_hist_prev,
    ),
    Condition(
        "histdn",
        "MACD hist падает",
        lambda f, p: f.macd_hist is not None
        and f.macd_hist_prev is not None
        and f.macd_hist < f.macd_hist_prev,
    ),
    Condition("macdup", "MACD выше сигнальной", lambda f, p: _above(f.macd_line, f.macd_signal)),
    Condition("macddn", "MACD ниже сигнальной", lambda f, p: _below(f.macd_line, f.macd_signal)),
    Condition("macdpos", "MACD выше нуля", lambda f, p: f.macd_line is not None and f.macd_line > 0),
    Condition("macdneg", "MACD ниже нуля", lambda f, p: f.macd_line is not None and f.macd_line < 0),
    # stop distance against volatility: the "noise" question
    Condition("risk05", "SL < 0.5 ATR", lambda f, p: _risk_band(p, f, 0.0, 0.5)),
    Condition("risk0510", "SL 0.5–1.0 ATR", lambda f, p: _risk_band(p, f, 0.5, 1.0)),
    Condition("risk10", "SL ≥ 1.0 ATR", lambda f, p: _risk_band(p, f, 1.0, 1e9)),
    # signal bar shape
    Condition("body05", "тело сигнала ≥ 0.5 ATR", lambda f, p: _body_at_least(f, 0.5)),
    Condition("body05l", "тело сигнала < 0.5 ATR", lambda f, p: _body_below(f, 0.5)),
    Condition("spanatr", "диапазон ≥ ATR", lambda f, p: _span_at_least(f, 1.0)),
    Condition("spanatrl", "диапазон < ATR", lambda f, p: _span_below(f, 1.0)),
    # trend filter
    Condition("trendup", "тренд вверх (SMA 20)", lambda f, p: _trend(f, "up")),
    Condition("trenddn", "тренд вниз (SMA 20)", lambda f, p: _trend(f, "down")),
    # signal bar direction against the trade
    Condition(
        "withdir", "сигнальный бар по направлению", lambda f, p: f.bull_bar == (p.direction == BULL)
    ),
    Condition(
        "againstdir", "сигнальный бар против направления", lambda f, p: f.bull_bar != (p.direction == BULL)
    ),
)


# ── cases ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TradeCase:
    """A plan plus the bar context it was taken in."""

    ticker: str
    timeframe: str
    plan: TradePlan
    features: Features
    candles: tuple[Candle, ...]


def build_cases(
    candles: Sequence[Candle],
    plans: Sequence[TradePlan],
    *,
    ticker: str,
    timeframe: str,
) -> list[TradeCase]:
    """Attach the signal-bar features and the slice to every plan."""
    features = bar_features(candles)
    series = tuple(candles)
    return [
        TradeCase(
            ticker=ticker,
            timeframe=timeframe,
            plan=plan,
            features=features[plan.signal_index],
            candles=series,
        )
        for plan in plans
    ]


# ── matrix ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Row:
    """One matrix row: SL and TP shares, the mean result and the expectancy."""

    label: str
    trades: int
    closed: int
    stopped: int
    taken: int
    unfinished: int
    sl_share: float
    tp_share: float
    open_share: float
    win_all_share: float
    mean_pct: float
    expectancy: float
    small: bool

    def describe(self) -> dict:
        return {
            "label": self.label,
            "trades": self.trades,
            "closed": self.closed,
            "stopped": self.stopped,
            "taken": self.taken,
            "unfinished": self.unfinished,
            "sl_share": round(self.sl_share, 4),
            "tp_share": round(self.tp_share, 4),
            "open_share": round(self.open_share, 4),
            "win_all_share": round(self.win_all_share, 4),
            "mean_pct": round(self.mean_pct, 3),
            "expectancy": round(self.expectancy, 3),
            "small": self.small,
        }


def _row(label: str, plans: Sequence[TradePlan], min_trades: int) -> Row:
    closed = [plan for plan in plans if plan.closed]
    stopped = sum(1 for plan in closed if plan.exit_kind == SL)
    taken = sum(1 for plan in closed if plan.exit_kind == TP)
    unfinished = sum(1 for plan in plans if plan.exit_kind == OPEN)
    pcts = [plan.result_pct for plan in closed if plan.result_pct is not None]
    rs = [plan.result_r for plan in closed if plan.result_r is not None]
    # Win rate over every trade with a result, unfinished included: the 30-bar
    # cap must not quietly remove the trades that were still running.
    rated = [plan.result_pct for plan in plans if plan.result_pct is not None]
    wins_all = sum(1 for value in rated if value > 0)
    count = len(plans)
    return Row(
        label=label,
        trades=count,
        closed=len(closed),
        stopped=stopped,
        taken=taken,
        unfinished=unfinished,
        sl_share=stopped / len(closed) if closed else 0.0,
        tp_share=taken / len(closed) if closed else 0.0,
        open_share=unfinished / count if count else 0.0,
        win_all_share=wins_all / len(rated) if rated else 0.0,
        mean_pct=mean(pcts) if pcts else 0.0,
        expectancy=mean(rs) if rs else 0.0,
        small=count < min_trades,
    )


def audit(
    cases: Sequence[TradeCase],
    direction: str,
    *,
    min_trades: int = 30,
    conditions: Sequence[Condition] = CONDITIONS,
) -> list[Row]:
    """The condition matrix of one direction; the first row is the whole set."""
    subset = [case for case in cases if case.plan.direction == direction]
    rows = [_row("все сделки", [case.plan for case in subset], min_trades)]
    for condition in conditions:
        hits = [case.plan for case in subset if condition.test(case.features, case.plan)]
        if not hits:
            continue
        rows.append(_row(condition.label, hits, min_trades))
    return rows


def audit_patterns(
    cases: Sequence[TradeCase], direction: str, *, min_trades: int = 30
) -> list[Row]:
    """The same matrix, grouped by formation instead of by indicator."""
    subset = [case for case in cases if case.plan.direction == direction]
    names: list[str] = []
    for case in subset:
        if case.plan.name not in names:
            names.append(case.plan.name)
    rows: list[Row] = []
    for name in names:
        plans = [case.plan for case in subset if case.plan.name == name]
        rows.append(_row(name, plans, min_trades))
    rows.sort(key=lambda row: (-row.trades, row.label))
    return rows


# ── excursions ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Excursion:
    """How far a trade travelled in R before its exit."""

    mfe_r: float
    mae_r: float
    bars_to_mfe: int
    bars_to_mae: int
    reached_1r_first: bool
    reached_2r_first: bool


def measure_excursion(
    candles: Sequence[Candle],
    entry_index: int,
    risk: float,
    long: bool,
    max_bars: int,
) -> Excursion | None:
    """Maximum favourable and adverse move within `max_bars` bars, in R.

    `reached_1r_first` answers the noise question: did the price reach +1R
    before it fell to -1R? If most trades do, the stop is too tight; if they do
    not, the price went against the entry from the start.
    """
    if risk <= 0 or entry_index >= len(candles) - 1:
        return None
    entry = candles[entry_index].open
    last = min(len(candles) - 1, entry_index + max_bars)
    mfe = mae = 0.0
    bars_mfe = bars_mae = 0
    first_1r: int | None = None
    first_2r: int | None = None
    first_against: int | None = None
    for index in range(entry_index + 1, last + 1):
        candle = candles[index]
        if long:
            favourable = (candle.high - entry) / risk
            adverse = (entry - candle.low) / risk
        else:
            favourable = (entry - candle.low) / risk
            adverse = (candle.high - entry) / risk
        if favourable > mfe:
            mfe, bars_mfe = favourable, index - entry_index
        if adverse > mae:
            mae, bars_mae = adverse, index - entry_index
        if first_1r is None and favourable >= 1.0:
            first_1r = index
        if first_2r is None and favourable >= 2.0:
            first_2r = index
        if first_against is None and adverse >= 1.0:
            first_against = index
    reached_1 = first_1r is not None and (first_against is None or first_1r <= first_against)
    reached_2 = first_2r is not None and (first_against is None or first_2r <= first_against)
    return Excursion(
        mfe_r=round(mfe, 2),
        mae_r=round(mae, 2),
        bars_to_mfe=bars_mfe,
        bars_to_mae=bars_mae,
        reached_1r_first=reached_1,
        reached_2r_first=reached_2,
    )


def percentile(values: Sequence[float], share: float) -> float:
    """Linear-interpolated percentile; 0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    weight = position - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def summarize_excursions(
    cases: Sequence[TradeCase], direction: str, *, max_bars: int = 30
) -> dict[str, float | int]:
    """Distribution of MFE and MAE and the "reached a target first" shares."""
    items: list[Excursion] = []
    for case in cases:
        plan = case.plan
        if plan.direction != direction or plan.entry_index is None or plan.entry_price is None:
            continue
        risk = _risk(plan)
        if risk is None:
            continue
        excursion = measure_excursion(
            case.candles, plan.entry_index, risk, plan.direction == BULL, max_bars
        )
        if excursion is not None:
            items.append(excursion)
    if not items:
        return {"trades": 0}
    mfe = [item.mfe_r for item in items]
    mae = [item.mae_r for item in items]
    return {
        "trades": len(items),
        "reached_1r_first": sum(1 for item in items if item.reached_1r_first),
        "reached_2r_first": sum(1 for item in items if item.reached_2r_first),
        "mfe_p25": round(percentile(mfe, 0.25), 2),
        "mfe_median": round(percentile(mfe, 0.5), 2),
        "mfe_p75": round(percentile(mfe, 0.75), 2),
        "mfe_p90": round(percentile(mfe, 0.90), 2),
        "mae_p25": round(percentile(mae, 0.25), 2),
        "mae_median": round(percentile(mae, 0.5), 2),
        "mae_p75": round(percentile(mae, 0.75), 2),
        "mae_p90": round(percentile(mae, 0.90), 2),
    }


# ── exit grid ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GridCell:
    """One (stop, target) pair: win share and the mean result per trade."""

    sl_multiple: float | None
    tp_multiple: float | None
    trades: int
    wins: int
    win_share: float
    mean_pct: float
    mean_r: float | None


def exit_grid(
    cases: Sequence[TradeCase],
    *,
    sl_multiples: Sequence[float] = (0.5, 1.0, 1.5, 2.0, 3.0),
    tp_multiples: Sequence[float] = (1.0, 2.0, 3.0, 4.0),
    max_bars: int = 30,
) -> list[GridCell]:
    """The same entries under ATR stops and R multiples, plus a time exit.

    A target in R has no meaning without a stop, so `stop=None` is only paired
    with `target=None`: that row is the pure directional edge of the entries.
    """
    stops: list[float | None] = [*sl_multiples, None]
    targets: list[float | None] = [*tp_multiples, None]
    cells: list[GridCell] = []
    for stop_multiple in stops:
        for target_multiple in targets:
            if stop_multiple is None and target_multiple is not None:
                continue
            results: list[float] = []
            wins = 0
            for case in cases:
                plan = case.plan
                if plan.entry_index is None or plan.entry_price is None:
                    continue
                atr_value = case.features.atr
                if not atr_value:
                    continue
                entry = plan.entry_price
                long = plan.direction == BULL
                if stop_multiple is None:
                    stop = take = None
                else:
                    risk = stop_multiple * atr_value
                    stop = entry - risk if long else entry + risk
                    take = (
                        None
                        if target_multiple is None
                        else (entry + target_multiple * risk if long else entry - target_multiple * risk)
                    )
                _, price, _ = walk_exit(
                    case.candles, plan.entry_index, stop, take, long, max_bars
                )
                sign = 1.0 if long else -1.0
                result = (price - entry) / entry * 100.0 * sign
                results.append(result)
                if result > 0:
                    wins += 1
            if not results:
                continue
            mean_r = None
            if stop_multiple is not None:
                # Result in R: the mean percent over the mean risk, in percent.
                mean_atr_pct = mean(
                    case.features.atr / case.plan.entry_price * 100.0
                    for case in cases
                    if case.features.atr and case.plan.entry_price
                )
                if mean_atr_pct:
                    mean_r = mean(results) / (stop_multiple * mean_atr_pct)
            cells.append(
                GridCell(
                    sl_multiple=stop_multiple,
                    tp_multiple=target_multiple,
                    trades=len(results),
                    wins=wins,
                    win_share=wins / len(results),
                    mean_pct=mean(results),
                    mean_r=mean_r,
                )
            )
    return cells


# ── unfinished trades ──────────────────────────────────────────────────────


def open_fate(
    cases: Sequence[TradeCase], *, max_bars: int = 30, extension: int = 60
) -> dict[str, float | int]:
    """Trades not closed within `max_bars` and what a longer window would do.

    The bar cap is a display limit, not a rule (ADR-047). This counts how many
    trades it affects and re-walks them to `extension` bars with the same levels.
    """
    open_cases = [case for case in cases if case.plan.exit_kind == OPEN]
    if not open_cases:
        return {"trades": 0, "extended": 0, "tp": 0, "sl": 0, "still_open": 0, "mean_pct": 0.0}
    tp = sl = still = 0
    results: list[float] = []
    for case in open_cases:
        plan = case.plan
        entry = plan.entry_price
        entry_index = plan.entry_index
        if entry is None or entry_index is None:
            continue
        long = plan.direction == BULL
        _, price, kind = walk_exit(
            case.candles, entry_index, plan.stop, plan.take, long, extension
        )
        if kind == TP:
            tp += 1
        elif kind == SL:
            sl += 1
        else:
            still += 1
        sign = 1.0 if long else -1.0
        results.append((price - entry) / entry * 100.0 * sign)
    return {
        "trades": len(open_cases),
        "extended": tp + sl,
        "tp": tp,
        "sl": sl,
        "still_open": still,
        "mean_pct": round(mean(results), 3),
    }


# ── inversion: the same signal traded the other way ─────────────────────────


def mirror_plan(
    plan: TradePlan, candles: Sequence[Candle], max_bars: int = DEFAULT_MAX_BARS
) -> TradePlan | None:
    """The same signal in the opposite direction with mirrored levels.

    The entry stays where it was; the stop and the take are reflected around
    it, so the risk and the target multiple are identical and only the side
    changes. This asks whether the formation marks the wrong side of the price.
    """
    entry = plan.entry_price
    entry_index = plan.entry_index
    if entry is None or entry_index is None or plan.take is None:
        return None
    risk = abs(entry - plan.stop)
    if risk <= 0:
        return None
    long = plan.direction != BULL
    stop = 2.0 * entry - plan.stop
    take = 2.0 * entry - plan.take
    exit_index, exit_price, exit_kind = walk_exit(
        candles, entry_index, stop, take, long, max_bars
    )
    sign = 1.0 if long else -1.0
    result_pct = (exit_price - entry) / entry * 100.0 * sign
    result_r = (exit_price - entry) / risk * sign
    days = (
        candles[exit_index].open_time - candles[entry_index].open_time
    ).total_seconds() / 86_400.0
    return TradePlan(
        name=plan.name,
        direction=BULL if long else BEAR,
        signal_index=plan.signal_index,
        entry_index=entry_index,
        entry_price=entry,
        stop=round(stop, 4),
        take=round(take, 4),
        exit_index=exit_index,
        exit_price=round(exit_price, 4),
        exit_kind=exit_kind,
        bars_held=exit_index - entry_index,
        days=round(days, 2),
        result_pct=round(result_pct, 2),
        result_r=round(result_r, 2),
    )


def mirror_cases(
    cases: Sequence[TradeCase], *, max_bars: int = DEFAULT_MAX_BARS
) -> list[TradeCase]:
    """Every case traded the other way; the formation name is kept."""
    out: list[TradeCase] = []
    for case in cases:
        plan = mirror_plan(case.plan, case.candles, max_bars)
        if plan is None:
            continue
        out.append(
            TradeCase(
                ticker=case.ticker,
                timeframe=case.timeframe,
                plan=plan,
                features=case.features,
                candles=case.candles,
            )
        )
    return out


@dataclass(frozen=True)
class InversionRow:
    """One formation traded as signalled and the same signals mirrored."""

    label: str
    trades: int
    win_as_is: float
    win_mirror: float
    exp_as_is: float
    exp_mirror: float
    small: bool

    def describe(self) -> dict:
        return {
            "label": self.label,
            "trades": self.trades,
            "win_as_is": round(self.win_as_is, 4),
            "win_mirror": round(self.win_mirror, 4),
            "exp_as_is": round(self.exp_as_is, 3),
            "exp_mirror": round(self.exp_mirror, 3),
            "small": self.small,
        }


def inversion_rows(
    cases: Sequence[TradeCase],
    direction: str,
    *,
    min_trades: int = 30,
    max_bars: int = DEFAULT_MAX_BARS,
) -> list[InversionRow]:
    """Formation by formation: as signalled against the mirrored trade."""
    subset = [case for case in cases if case.plan.direction == direction]
    mirrored = mirror_cases(subset, max_bars=max_bars)
    names: list[str] = []
    for case in subset:
        if case.plan.name not in names:
            names.append(case.plan.name)
    rows: list[InversionRow] = []
    for name in names:
        originals = [case.plan for case in subset if case.plan.name == name]
        flipped = [case.plan for case in mirrored if case.plan.name == name]
        if not flipped:
            continue
        as_is = _row(name, originals, min_trades)
        other = _row(name, flipped, min_trades)
        rows.append(
            InversionRow(
                label=name,
                trades=as_is.trades,
                win_as_is=as_is.win_all_share,
                win_mirror=other.win_all_share,
                exp_as_is=as_is.expectancy,
                exp_mirror=other.expectancy,
                small=as_is.small,
            )
        )
    rows.sort(key=lambda row: (-row.trades, row.label))
    return rows


# ── exit timing ────────────────────────────────────────────────────────────


def exit_timing(
    cases: Sequence[TradeCase], direction: str, *, max_bars: int = DEFAULT_MAX_BARS
) -> dict[str, float | int]:
    """When the trades close: bars to the stop and to the target.

    A stop hit on the very next bar means the entry was on the wrong side, not
    that the stop was too tight: there was no room for noise at all.
    """
    plans = [case.plan for case in cases if case.plan.direction == direction]
    tp = [plan.bars_held for plan in plans if plan.exit_kind == TP and plan.bars_held is not None]
    sl = [plan.bars_held for plan in plans if plan.exit_kind == SL and plan.bars_held is not None]
    open_bars = [
        plan.bars_held for plan in plans if plan.exit_kind == OPEN and plan.bars_held is not None
    ]

    def share(values: list[int], limit: int) -> float:
        if not values:
            return 0.0
        return sum(1 for value in values if value <= limit) / len(values)

    return {
        "tp": len(tp),
        "sl": len(sl),
        "open": len(open_bars),
        "max_bars": max_bars,
        "tp_median_bars": round(percentile([float(value) for value in tp], 0.5), 1),
        "sl_median_bars": round(percentile([float(value) for value in sl], 0.5), 1),
        "sl_within_1": round(share(sl, 1), 4),
        "sl_within_3": round(share(sl, 3), 4),
        "sl_within_5": round(share(sl, 5), 4),
        "tp_within_5": round(share(tp, 5), 4),
        "tp_within_10": round(share(tp, 10), 4),
    }


# ── noise floor: random entries with the same geometry ──────────────────────


def random_baseline(
    cases: Sequence[TradeCase],
    direction: str,
    *,
    trials: int = 200,
    seed: int = 7,
    max_bars: int = DEFAULT_MAX_BARS,
) -> dict[str, float | int]:
    """Random entries with the risk and target of the real trades: the noise floor.

    The bar is drawn uniformly from the same series, the stop distance as a
    share of the entry and the target multiple are kept. Repeating the draw
    `trials` times gives the win share an entry with no formation knowledge
    produces; a real win rate that stays inside that band is not an edge.
    """
    subset = [
        case
        for case in cases
        if case.plan.direction == direction
        and case.plan.entry_price is not None
        and case.plan.entry_index is not None
        and case.plan.take is not None
    ]
    geometry: list[tuple[Sequence[Candle], bool, float, float]] = []
    for case in subset:
        entry = case.plan.entry_price
        take = case.plan.take
        if entry is None or take is None:
            continue
        risk = abs(entry - case.plan.stop)
        if risk <= 0:
            continue
        if len(case.candles) - max_bars - 2 <= 0:
            continue
        geometry.append(
            (
                case.candles,
                case.plan.direction == BULL,
                risk / entry,
                abs(take - entry) / risk,
            )
        )
    if not geometry:
        return {"trials": 0}
    rng = random.Random(seed)
    wins_series: list[float] = []
    means_series: list[float] = []
    for _ in range(trials):
        results: list[float] = []
        for candles, long, risk_pct, multiple in geometry:
            index = rng.randint(1, len(candles) - max_bars - 2)
            entry = candles[index].open
            risk = entry * risk_pct
            stop = entry - risk if long else entry + risk
            take = entry + multiple * risk if long else entry - multiple * risk
            _, price, _ = walk_exit(candles, index, stop, take, long, max_bars)
            sign = 1.0 if long else -1.0
            results.append((price - entry) / entry * 100.0 * sign)
        if results:
            wins_series.append(sum(1 for value in results if value > 0) / len(results))
            means_series.append(mean(results))
    if not wins_series:
        return {"trials": 0}
    return {
        "trials": len(wins_series),
        "trades_per_trial": len(geometry),
        "win_median": round(percentile(wins_series, 0.5), 4),
        "win_p10": round(percentile(wins_series, 0.1), 4),
        "win_p90": round(percentile(wins_series, 0.9), 4),
        "mean_pct_median": round(percentile(means_series, 0.5), 3),
        "mean_pct_p10": round(percentile(means_series, 0.1), 3),
        "mean_pct_p90": round(percentile(means_series, 0.9), 3),
    }
