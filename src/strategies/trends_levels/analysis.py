"""Direction study of Trends Levels signals (ADR-067).

For every signal (the break bar, ADR-067) the study looks at what happens after
the entry: the open of the next weekday bar. The window is `WINDOW_BARS`
weekday candles starting with the entry bar; a signal without the full window
is counted, not studied, so every metric uses the same horizon.

What is measured (all in percent of the entry price):

- `mfe_pct` / `mae_pct` — the farthest move in the signal direction and against
  it inside the window (`max_up_pct` / `max_down_pct` are the raw up/down moves
  from the entry, the direction decides which is which);
- `close_return_pct` — the close of the last window bar against the entry, with
  the sign of the signal direction;
- `up_bars` / `down_bars` — candles with `close > open` / `close < open`;
- `horizons` — the signed return at 5, 10, 20 and 30 bars.

Three verdicts per signal, each shown in the report:

- `right_mfe`: the move in the signal direction was larger than the move against;
- `right_bars`: most window candles went in the signal direction;
- `right_close`: the window closed in the signal direction;
- `right` (the headline): `right_mfe and right_bars` — the price went further in
  the signal direction and most candles of the window agreed.

Factors on the break bar, known when the signal is made: the volume over the
mean of the previous 20 bars, the close against EMA100 and EMA200, MACD(12,26,9)
against its signal line, and Wilder RSI(14). The report compares the share of
right signals with the factor for and against the signal direction.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from src.market_data.models import Candle

from .config import get_default_config
from .extrema import without_weekend
from .indicators import (
    DEFAULT_EMA_FAST,
    DEFAULT_EMA_SLOW,
    DEFAULT_MACD_SIGNAL,
    DEFAULT_RSI_PERIOD,
    DEFAULT_VOLUME_WINDOW,
    ema_series,
    macd_series,
    rsi_series,
    volume_ratio,
)
from .signals import BEARISH, BULLISH, scan_signals

STUDIED = "studied"
NO_ENTRY_BAR = "no_entry_bar"
SHORT_WINDOW = "short_window"

WINDOW_BARS = 30
HORIZONS = (5, 10, 20, 30)
EMA_FAST = 100
EMA_SLOW = 200
ANGLE_BUCKETS = ((20.0, 35.0, "20–35°"), (35.0, 50.0, "35–50°"), (50.0, 65.0, "50–65°"), (65.0, 80.0, "65–80°"))


@dataclass(frozen=True)
class SignalStudy:
    """One signal and what the window after its entry shows."""

    ticker: str
    timeframe: str
    break_time: datetime
    direction: str
    kind: str
    angle_deg: float
    sources: int
    status: str = STUDIED
    entry_time: datetime | None = None
    entry_price: float | None = None
    bars: int = 0
    up_bars: int = 0
    down_bars: int = 0
    flat_bars: int = 0
    max_up_pct: float | None = None
    max_down_pct: float | None = None
    mfe_pct: float | None = None
    mae_pct: float | None = None
    close_return_pct: float | None = None
    horizons: dict[int, float] = field(default_factory=dict)
    right_mfe: bool | None = None
    right_close: bool | None = None
    right_bars: bool | None = None
    right: bool | None = None
    volume_ratio: float | None = None
    ema100: float | None = None
    ema200: float | None = None
    above_ema100: bool | None = None
    above_ema200: bool | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_hist: float | None = None
    macd_bullish: bool | None = None
    rsi: float | None = None

    @property
    def studied(self) -> bool:
        return self.status == STUDIED

    def describe(self) -> dict:
        """JSON-ready row for the report table."""
        return {
            "ticker": self.ticker,
            "timeframe": self.timeframe,
            "break_time": self.break_time.isoformat(timespec="minutes"),
            "entry_time": self.entry_time.isoformat(timespec="minutes") if self.entry_time else None,
            "direction": self.direction,
            "kind": self.kind,
            "angle_deg": round(self.angle_deg, 1),
            "sources": self.sources,
            "status": self.status,
            "entry_price": round(self.entry_price, 2) if self.entry_price is not None else None,
            "bars": self.bars,
            "up_bars": self.up_bars,
            "down_bars": self.down_bars,
            "flat_bars": self.flat_bars,
            "mfe_pct": _round(self.mfe_pct),
            "mae_pct": _round(self.mae_pct),
            "close_return_pct": _round(self.close_return_pct),
            "right": self.right,
            "right_mfe": self.right_mfe,
            "right_close": self.right_close,
            "right_bars": self.right_bars,
            "volume_ratio": _round(self.volume_ratio),
            "above_ema100": self.above_ema100,
            "above_ema200": self.above_ema200,
            "macd_bullish": self.macd_bullish,
            "rsi": _round(self.rsi),
        }


@dataclass(frozen=True)
class SeriesStudy:
    """Signals of one ticker/timeframe slice and the counters around them."""

    ticker: str
    timeframe: str
    bars: int
    weekend_dropped: int
    signals: tuple[SignalStudy, ...] = ()
    extensions: int = 0
    broken: int = 0
    broken_before_known: int = 0

    def describe(self) -> dict:
        studied = [item for item in self.signals if item.studied]
        return {
            "ticker": self.ticker,
            "timeframe": self.timeframe,
            "bars": self.bars,
            "weekend_dropped": self.weekend_dropped,
            "signals": len(self.signals),
            "studied": len(studied),
            "no_entry_bar": sum(1 for item in self.signals if item.status == NO_ENTRY_BAR),
            "short_window": sum(1 for item in self.signals if item.status == SHORT_WINDOW),
            "extensions": self.extensions,
            "broken": self.broken,
            "broken_before_known": self.broken_before_known,
        }


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _signed_return(entry: float, price: float, direction: str) -> float:
    raw = (price - entry) / entry * 100.0
    return raw if direction == BULLISH else -raw


def analyze_series(
    candles: Sequence[Candle],
    *,
    ticker: str,
    timeframe: str,
    config: dict | None = None,
    window_bars: int = WINDOW_BARS,
    horizons: Sequence[int] = HORIZONS,
) -> SeriesStudy:
    """Scan the signals of one slice and study the window after every entry."""
    cfg = config if config is not None else get_default_config(timeframe)
    kept = list(candles)
    dropped = 0
    if cfg.get("exclude_weekend", True):
        kept, _ = without_weekend(candles)
        dropped = len(candles) - len(kept)
    if not kept:
        return SeriesStudy(ticker=ticker, timeframe=timeframe, bars=0, weekend_dropped=dropped)

    scan = scan_signals(kept, cfg, timeframe=timeframe)
    closes = [candle.close for candle in kept]
    volumes = [candle.volume for candle in kept]
    ema100 = ema_series(closes, EMA_FAST)
    ema200 = ema_series(closes, EMA_SLOW)
    macd, macd_signal, macd_hist = macd_series(
        closes, fast=DEFAULT_EMA_FAST, slow=DEFAULT_EMA_SLOW, signal=DEFAULT_MACD_SIGNAL
    )
    rsi = rsi_series(closes, DEFAULT_RSI_PERIOD)

    studies: list[SignalStudy] = []
    for signal in scan.signals:
        bar = kept[signal.break_index]
        ratio = volume_ratio(volumes, signal.break_index, DEFAULT_VOLUME_WINDOW)
        line_100 = ema100[signal.break_index]
        line_200 = ema200[signal.break_index]
        factors = {
            "volume_ratio": ratio,
            "ema100": line_100,
            "ema200": line_200,
            "above_ema100": None if line_100 is None else bar.close > line_100,
            "above_ema200": None if line_200 is None else bar.close > line_200,
            "macd": macd[signal.break_index],
            "macd_signal": macd_signal[signal.break_index],
            "macd_hist": macd_hist[signal.break_index],
            "macd_bullish": _macd_bullish(macd, macd_signal, signal.break_index),
            "rsi": rsi[signal.break_index],
        }
        entry_index = signal.break_index + 1
        if entry_index >= len(kept):
            studies.append(
                _study(ticker, timeframe, signal, bar.open_time, NO_ENTRY_BAR, factors)
            )
            continue
        entry_bar = kept[entry_index]
        if entry_index + window_bars > len(kept):
            studies.append(
                _study(
                    ticker,
                    timeframe,
                    signal,
                    bar.open_time,
                    SHORT_WINDOW,
                    factors,
                    entry_time=entry_bar.open_time,
                    entry_price=entry_bar.open,
                    bars=len(kept) - entry_index,
                )
            )
            continue
        window = kept[entry_index : entry_index + window_bars]
        studies.append(
            _studied(
                ticker,
                timeframe,
                signal,
                bar.open_time,
                entry_bar,
                window,
                factors,
                kept,
                entry_index,
                horizons,
            )
        )

    return SeriesStudy(
        ticker=ticker,
        timeframe=timeframe,
        bars=len(kept),
        weekend_dropped=dropped,
        signals=tuple(studies),
        extensions=scan.extensions,
        broken=scan.broken,
        broken_before_known=scan.broken_before_known,
    )


def _macd_bullish(
    macd: Sequence[float | None], signal_line: Sequence[float | None], index: int
) -> bool | None:
    line = macd[index]
    base = signal_line[index]
    if line is None or base is None:
        return None
    return line > base


def _study(
    ticker: str,
    timeframe: str,
    signal,
    break_time: datetime,
    status: str,
    factors: dict,
    *,
    entry_time: datetime | None = None,
    entry_price: float | None = None,
    bars: int = 0,
) -> SignalStudy:
    return SignalStudy(
        ticker=ticker,
        timeframe=timeframe,
        break_time=break_time,
        direction=signal.direction,
        kind=signal.kind,
        angle_deg=signal.angle_deg,
        sources=signal.sources,
        status=status,
        entry_time=entry_time,
        entry_price=entry_price,
        bars=bars,
        **factors,
    )


def _studied(
    ticker: str,
    timeframe: str,
    signal,
    break_time: datetime,
    entry_bar: Candle,
    window: Sequence[Candle],
    factors: dict,
    kept: Sequence[Candle],
    entry_index: int,
    horizons: Sequence[int],
) -> SignalStudy:
    entry = entry_bar.open
    highest = max(candle.high for candle in window)
    lowest = min(candle.low for candle in window)
    max_up = (highest - entry) / entry * 100.0
    max_down = (entry - lowest) / entry * 100.0
    if signal.direction == BULLISH:
        mfe, mae = max_up, max_down
    else:
        mfe, mae = max_down, max_up
    up_bars = sum(1 for candle in window if candle.close > candle.open)
    down_bars = sum(1 for candle in window if candle.close < candle.open)
    flat_bars = len(window) - up_bars - down_bars
    close_return = _signed_return(entry, window[-1].close, signal.direction)
    horizon_returns: dict[int, float] = {}
    for horizon in horizons:
        index = entry_index + horizon - 1
        if index < len(kept):
            horizon_returns[horizon] = _signed_return(entry, kept[index].close, signal.direction)
    right_mfe = mfe > mae
    right_close = close_return > 0.0
    right_bars = up_bars > down_bars if signal.direction == BULLISH else down_bars > up_bars
    return SignalStudy(
        ticker=ticker,
        timeframe=timeframe,
        break_time=break_time,
        direction=signal.direction,
        kind=signal.kind,
        angle_deg=signal.angle_deg,
        sources=signal.sources,
        status=STUDIED,
        entry_time=entry_bar.open_time,
        entry_price=entry,
        bars=len(window),
        up_bars=up_bars,
        down_bars=down_bars,
        flat_bars=flat_bars,
        max_up_pct=max_up,
        max_down_pct=max_down,
        mfe_pct=mfe,
        mae_pct=mae,
        close_return_pct=close_return,
        horizons=horizon_returns,
        right_mfe=right_mfe,
        right_close=right_close,
        right_bars=right_bars,
        right=right_mfe and right_bars,
        **factors,
    )


# ── aggregation ──────────────────────────────────────────────────────────────


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(studies: Sequence[SignalStudy], label: str) -> dict:
    """Headline numbers of one group of studied signals."""
    rows = [item for item in studies if item.studied]
    total = len(rows)
    right = sum(1 for item in rows if item.right)
    mfe = [item.mfe_pct for item in rows if item.mfe_pct is not None]
    mae = [item.mae_pct for item in rows if item.mae_pct is not None]
    close_returns = [item.close_return_pct for item in rows if item.close_return_pct is not None]
    up = [float(item.up_bars) for item in rows]
    down = [float(item.down_bars) for item in rows]
    return {
        "label": label,
        "signals": total,
        "right": right,
        "right_share": _share(right, total),
        "right_mfe_share": _share(sum(1 for item in rows if item.right_mfe), total),
        "right_close_share": _share(sum(1 for item in rows if item.right_close), total),
        "right_bars_share": _share(sum(1 for item in rows if item.right_bars), total),
        "avg_mfe": _round(_mean(mfe)),
        "avg_mae": _round(_mean(mae)),
        "avg_close": _round(_mean(close_returns)),
        "avg_up_bars": _round(_mean(up), 1),
        "avg_down_bars": _round(_mean(down), 1),
    }


def _share(part: int, total: int) -> float | None:
    return round(part / total * 100.0, 1) if total else None


def _group(
    studies: Sequence[SignalStudy], key: str, label: str, order: Sequence[str] | None = None
) -> list[dict]:
    buckets: dict[str, list[SignalStudy]] = {}
    for item in studies:
        if not item.studied:
            continue
        value = getattr(item, key)
        buckets.setdefault(str(value), []).append(item)
    if order is not None:
        return [summarize(buckets[name], name) for name in order if buckets.get(name)]
    rows = [summarize(buckets[name], name) for name in sorted(buckets)]
    rows.sort(key=lambda row: (row["signals"], row["label"]), reverse=True)
    return rows


def angle_bucket(angle: float) -> str:
    for low, high, label in ANGLE_BUCKETS:
        if low <= angle < high:
            return label
    return ANGLE_BUCKETS[-1][2]


def _angle_groups(studies: Sequence[SignalStudy]) -> list[dict]:
    buckets: dict[str, list[SignalStudy]] = {}
    for item in studies:
        if item.studied:
            buckets.setdefault(angle_bucket(item.angle_deg), []).append(item)
    return [
        summarize(buckets[label], label)
        for _, _, label in ANGLE_BUCKETS
        if buckets.get(label)
    ]


def _factor_rows(
    studies: Sequence[SignalStudy], name: str, title: str, question: str
) -> dict:
    """Factor split: the same signal set cut by one value known at the signal bar."""
    rows: list[dict] = []
    if name == "volume":
        above = [item for item in studies if item.studied and item.volume_ratio is not None and item.volume_ratio >= 1.0]
        below = [item for item in studies if item.studied and item.volume_ratio is not None and item.volume_ratio < 1.0]
        unknown = [item for item in studies if item.studied and item.volume_ratio is None]
        rows.append(summarize(above, "объём выше среднего (≥1.0×)"))
        rows.append(summarize(below, "объём ниже среднего (<1.0×)"))
        if unknown:
            rows.append(summarize(unknown, "нет базы объёма"))
    elif name in ("ema100", "ema200"):
        attribute = f"above_{name}"
        above = [item for item in studies if item.studied and getattr(item, attribute) is True]
        below = [item for item in studies if item.studied and getattr(item, attribute) is False]
        agree = [
            item
            for item in studies
            if item.studied
            and getattr(item, attribute) is not None
            and getattr(item, attribute) == (item.direction == BULLISH)
        ]
        against = [
            item
            for item in studies
            if item.studied
            and getattr(item, attribute) is not None
            and getattr(item, attribute) != (item.direction == BULLISH)
        ]
        rows.append(summarize(above, f"close выше {name.upper()}"))
        rows.append(summarize(below, f"close ниже {name.upper()}"))
        rows.append(summarize(agree, f"согласовано с сигналом (лонг выше / шорт ниже {name.upper()})"))
        rows.append(summarize(against, "против сигнала"))
    elif name == "macd":
        bullish = [item for item in studies if item.studied and item.macd_bullish is True]
        bearish = [item for item in studies if item.studied and item.macd_bullish is False]
        agree = [
            item
            for item in studies
            if item.studied
            and item.macd_bullish is not None
            and item.macd_bullish == (item.direction == BULLISH)
        ]
        against = [
            item
            for item in studies
            if item.studied
            and item.macd_bullish is not None
            and item.macd_bullish != (item.direction == BULLISH)
        ]
        rows.append(summarize(bullish, "MACD выше сигнальной"))
        rows.append(summarize(bearish, "MACD ниже сигнальной"))
        rows.append(summarize(agree, "согласовано с сигналом"))
        rows.append(summarize(against, "против сигнала"))
    elif name == "rsi":
        zones = (
            ("< 30", lambda value: value < 30.0),
            ("30–50", lambda value: 30.0 <= value < 50.0),
            ("50–70", lambda value: 50.0 <= value < 70.0),
            ("> 70", lambda value: value >= 70.0),
        )
        for label, predicate in zones:
            bucket = [
                item
                for item in studies
                if item.studied and item.rsi is not None and predicate(item.rsi)
            ]
            if bucket:
                rows.append(summarize(bucket, f"RSI {label}"))
    return {"key": name, "title": title, "question": question, "rows": rows}


def factor_breakdown(studies: Sequence[SignalStudy]) -> list[dict]:
    """All factor cuts of the studied signals."""
    return [
        _factor_rows(
            studies,
            "volume",
            "Объём на баре пробоя",
            "Пробой на объёме выше среднего (20 баров) отличается от пробоя на тихом рынке?",
        ),
        _factor_rows(
            studies,
            "ema100",
            "Цена против EMA100",
            "Совпадает ли сторона EMA100 с направлением сигнала и помогает ли это?",
        ),
        _factor_rows(
            studies,
            "ema200",
            "Цена против EMA200",
            "Совпадает ли сторона EMA200 с направлением сигнала и помогает ли это?",
        ),
        _factor_rows(
            studies,
            "macd",
            "MACD(12,26,9)",
            "MACD выше или ниже сигнальной линии на баре пробоя?",
        ),
        _factor_rows(
            studies,
            "rsi",
            "RSI(14) Wilder",
            "В какой зоне RSI был на баре пробоя?",
        ),
    ]


def horizon_breakdown(studies: Sequence[SignalStudy], horizons: Sequence[int] = HORIZONS) -> list[dict]:
    """Share of positive returns at each horizon (signed by the signal direction)."""
    rows: list[dict] = []
    for horizon in horizons:
        values = [
            item.horizons[horizon]
            for item in studies
            if item.studied and horizon in item.horizons
        ]
        positive = sum(1 for value in values if value > 0.0)
        rows.append(
            {
                "bars": horizon,
                "signals": len(values),
                "positive_share": _share(positive, len(values)),
                "avg_return": _round(_mean(values)),
            }
        )
    return rows


def build_report_payload(
    series: Sequence[SeriesStudy],
    *,
    generated_at: str,
    bars: int = 0,
    window_bars: int = WINDOW_BARS,
    horizons: Sequence[int] = HORIZONS,
) -> dict:
    """The whole report: totals, groups, factors, horizons and the signal rows."""
    studies = [item for study in series for item in study.signals]
    total_row = summarize(studies, "все")
    studied = [item for item in studies if item.studied]
    bullish = [item for item in studied if item.direction == BULLISH]
    bearish = [item for item in studied if item.direction == BEARISH]
    group_rows: list[dict] = []
    keys = sorted({(item.timeframe, item.ticker, item.direction) for item in studied})
    for timeframe, ticker, direction in keys:
        bucket = [
            item
            for item in studied
            if item.timeframe == timeframe and item.ticker == ticker and item.direction == direction
        ]
        row = summarize(bucket, f"{ticker} · {timeframe} · {direction}")
        row.update({"ticker": ticker, "timeframe": timeframe, "direction": direction})
        group_rows.append(row)
    return {
        "meta": {
            "generated_at": generated_at,
            "bars": bars,
            "window_bars": window_bars,
            "horizons": list(horizons),
            "ema_fast": EMA_FAST,
            "ema_slow": EMA_SLOW,
            "macd": [DEFAULT_EMA_FAST, DEFAULT_EMA_SLOW, DEFAULT_MACD_SIGNAL],
            "rsi_period": DEFAULT_RSI_PERIOD,
            "volume_window": DEFAULT_VOLUME_WINDOW,
            "timeframes": sorted({item.timeframe for item in series}),
            "tickers": sorted({item.ticker for item in series}),
        },
        "totals": {
            **total_row,
            "all_signals": len(studies),
            "studied": len(studied),
            "no_entry_bar": sum(1 for item in studies if item.status == NO_ENTRY_BAR),
            "short_window": sum(1 for item in studies if item.status == SHORT_WINDOW),
            "bullish": len(bullish),
            "bearish": len(bearish),
        },
        "by_direction": [
            summarize(bullish, "BULLISH (лонг)"),
            summarize(bearish, "BEARISH (шорт)"),
        ],
        "by_timeframe": _group(studies, "timeframe", "timeframe"),
        "by_ticker": _group(studies, "ticker", "ticker"),
        "by_kind": _group(studies, "kind", "kind", order=("high", "low")),
        "by_angle": _angle_groups(studies),
        "groups": group_rows,
        "horizons": horizon_breakdown(studies, horizons),
        "factors": factor_breakdown(studies),
        "series": [study.describe() for study in series],
        "signals": [item.describe() for item in studies],
    }
