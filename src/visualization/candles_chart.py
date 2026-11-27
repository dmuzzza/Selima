"""Static candle chart for manual hypothesis work (ADR-039).

One self-contained HTML file instead of a running server: the point is to put a
few windows side by side and draw on them by hand. Layers, all optional except
the candles themselves:

- candles and volume;
- strategy signals (triangles on the signal bar);
- backtest trades (entry, exit, holding line, TP/SL when the levels are finite);
- dividend ex-bars from `config/dividends.json`, applied events only;
- weekend bars by the MSK weekday (ADR-031), not by `candle_source`;
- indicator overlays passed by the caller (`LineOverlay`, ADR-040).

The module is pure: no database, no network, no clock. The caller passes the
same series the backtest sees (`prepare_candles()`), so the picture and the
numbers cannot drift apart.

Drawing tools are enabled in the modebar. Plotly keeps shapes in the browser
session only: reloading the page or regenerating the file loses them, which is
why the file is a snapshot, not a workspace.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from src.market_data.models import Candle
from src.strategies.base_strategy import Signal, Trade

MSK = timezone(timedelta(hours=3))


@dataclass(frozen=True)
class LineOverlay:
    """One extra line over the candles, aligned with the series by index.

    Used for indicator comparisons (baseline MA against the deadband line,
    ADR-040): the caller decides the colour, so the same figure can show several
    variants without the chart module knowing what they mean.
    """

    name: str
    values: Sequence[float | None]
    color: str
    width: float = 1.4
    dash: str = "solid"

#: Modebar configuration written into the HTML: drawing tools and a PNG export.
DRAW_CONFIG: dict = {
    "displaylogo": False,
    "scrollZoom": True,
    "modeBarButtonsToAdd": ["drawline", "drawrect", "drawcircle", "eraseshape"],
    "toImageButtonOptions": {"format": "png", "scale": 2},
}

_LONG_COLOR = "#1f7a3f"
_SHORT_COLOR = "#b03a2e"
_EX_DIVIDEND_COLOR = "#c8a000"
_WEEKEND_COLOR = "#7f8c8d"


def msk_weekday(moment: datetime) -> int:
    """Weekday in Moscow time.

    Bars from `HistoryManager` are already aware and in MSK; a naive value is
    taken as MSK as-is. The rule is the one fixed in ADR-031: the session
    calendar decides, not `candle_source`.
    """
    if moment.tzinfo is not None:
        return moment.astimezone(MSK).weekday()
    return moment.weekday()


def weekend_flags(candles: Sequence[Candle]) -> list[bool]:
    """True for bars whose MSK weekday is Saturday or Sunday."""
    return [msk_weekday(candle.open_time) >= 5 for candle in candles]


def trade_bps(trade: Trade) -> float | None:
    """Net result in basis points of the position notional.

    `quantity` is the position size in rubles (domain invariant), so the
    per-trade return is `pnl_net / quantity`; no price lookup is needed.
    """
    if trade.pnl_net is None or not trade.quantity:
        return None
    return trade.pnl_net / trade.quantity * 10_000.0


def _hover_text(trade: Trade) -> str:
    direction = "LONG" if trade.is_long() else "SHORT"
    parts = [f"#{trade.trade_id} {direction}", f"entry {trade.entry_price:.2f}"]
    if trade.exit_price is not None:
        parts.append(f"exit {trade.exit_price:.2f}")
    else:
        parts.append("open")
    if trade.pnl_net is not None:
        parts.append(f"net {trade.pnl_net:+.2f} RUB")
    bps = trade_bps(trade)
    if bps is not None:
        parts.append(f"{bps:+.2f} bps")
    if trade.exit_reason:
        parts.append(f"exit {trade.exit_reason}")
    return "<br>".join(parts)


def _bar_for(candles: Sequence[Candle], moment: datetime) -> Candle | None:
    """Candle at `moment`: exact match first, then the first bar of that date."""
    for candle in candles:
        if candle.open_time == moment:
            return candle
    target = moment.date()
    for candle in candles:
        if candle.open_time.date() == target:
            return candle
    return None


def _add_candles(fig: go.Figure, candles: Sequence[Candle]) -> None:
    fig.add_trace(
        go.Candlestick(
            x=[candle.open_time for candle in candles],
            open=[candle.open for candle in candles],
            high=[candle.high for candle in candles],
            low=[candle.low for candle in candles],
            close=[candle.close for candle in candles],
            name="OHLC",
            increasing=dict(fillcolor="#27807D", line=dict(color="#1a4d47", width=0.5)),
            decreasing=dict(fillcolor="#B73767", line=dict(color="#c62828", width=0.5)),
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Bar(
            x=[candle.open_time for candle in candles],
            y=[candle.volume for candle in candles],
            name="Volume",
            marker=dict(color="rgba(120, 120, 120, 0.35)"),
            showlegend=False,
        ),
        row=2,
        col=1,
    )


def _add_overlays(
    fig: go.Figure, candles: Sequence[Candle], overlays: Sequence[LineOverlay]
) -> None:
    """Extra lines over the candles; `None` gaps are skipped, not zero-filled."""
    times = [candle.open_time for candle in candles]
    for overlay in overlays:
        if len(overlay.values) != len(candles):
            raise ValueError(
                f"overlay {overlay.name!r} has {len(overlay.values)} values "
                f"for {len(candles)} bars"
            )
        fig.add_trace(
            go.Scatter(
                x=times,
                y=list(overlay.values),
                mode="lines",
                name=overlay.name,
                line=dict(color=overlay.color, width=overlay.width, dash=overlay.dash),
                connectgaps=False,
                hovertemplate=f"{overlay.name} %{{y:.2f}}<extra></extra>",
            ),
            row=1,
            col=1,
        )


def _add_signals(fig: go.Figure, signals: Sequence[Signal]) -> None:
    groups = (
        ("signal long", "BULLISH", "triangle-up", _LONG_COLOR),
        ("signal short", "BEARISH", "triangle-down", _SHORT_COLOR),
    )
    for name, signal_type, symbol, color in groups:
        selected = [signal for signal in signals if signal.signal_type == signal_type]
        if not selected:
            continue
        fig.add_trace(
            go.Scatter(
                x=[signal.timestamp for signal in selected],
                y=[signal.price for signal in selected],
                mode="markers",
                name=name,
                marker=dict(symbol=symbol, size=10, color=color),
                hovertemplate="signal %{y:.2f}<br>%{x}<extra></extra>",
            ),
            row=1,
            col=1,
        )


def _add_trades(fig: go.Figure, trades: Sequence[Trade]) -> None:
    """Entries, exits, holding lines and finite TP/SL levels."""
    closed = [trade for trade in trades if trade.exit_time is not None]

    for name, is_long, color in (
        ("entry long", True, _LONG_COLOR),
        ("entry short", False, _SHORT_COLOR),
    ):
        selected = [trade for trade in trades if trade.is_long() is is_long]
        if not selected:
            continue
        fig.add_trace(
            go.Scatter(
                x=[trade.entry_time for trade in selected],
                y=[trade.entry_price for trade in selected],
                mode="markers",
                name=name,
                marker=dict(symbol="circle-open", size=8, color=color, line=dict(width=1.5)),
                text=[_hover_text(trade) for trade in selected],
                hoverinfo="text",
            ),
            row=1,
            col=1,
        )

    if closed:
        fig.add_trace(
            go.Scatter(
                x=[trade.exit_time for trade in closed],
                y=[trade.exit_price for trade in closed],
                mode="markers",
                name="exit",
                marker=dict(
                    symbol="x-thin",
                    size=9,
                    color=[
                        _LONG_COLOR if (trade.pnl_net or 0) >= 0 else _SHORT_COLOR
                        for trade in closed
                    ],
                    line=dict(width=1.5),
                ),
                text=[_hover_text(trade) for trade in closed],
                hoverinfo="text",
            ),
            row=1,
            col=1,
        )

    line_x: list[datetime | None] = []
    line_y: list[float | None] = []
    for trade in closed:
        line_x.extend([trade.entry_time, trade.exit_time, None])
        line_y.extend([trade.entry_price, trade.exit_price, None])
    if line_x:
        fig.add_trace(
            go.Scatter(
                x=line_x,
                y=line_y,
                mode="lines",
                name="holding",
                line=dict(color="rgba(70, 70, 70, 0.45)", width=1),
                hoverinfo="skip",
                showlegend=False,
            ),
            row=1,
            col=1,
        )

    # `by_rule` policies return infinite levels, so a rule-based run simply has
    # no TP/SL layer instead of a line at +/-inf stretching the y-axis.
    for name, attribute, color in (
        ("TP", "tp_level", _LONG_COLOR),
        ("SL", "sl_level", _SHORT_COLOR),
    ):
        level_x: list[datetime | None] = []
        level_y: list[float | None] = []
        for trade in closed:
            level = getattr(trade, attribute)
            if level is None or not math.isfinite(level):
                continue
            level_x.extend([trade.entry_time, trade.exit_time, None])
            level_y.extend([level, level, None])
        if not level_x:
            continue
        fig.add_trace(
            go.Scatter(
                x=level_x,
                y=level_y,
                mode="lines",
                name=name,
                line=dict(color=color, width=1, dash="dot"),
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )


def _add_ex_bars(
    fig: go.Figure, candles: Sequence[Candle], ex_bars: Sequence[datetime]
) -> None:
    xs: list[datetime] = []
    ys: list[float] = []
    for moment in ex_bars:
        candle = _bar_for(candles, moment)
        if candle is None:
            continue
        xs.append(candle.open_time)
        ys.append(candle.high)
    if not xs:
        return
    fig.add_trace(
        go.Scatter(
            x=xs,
            y=ys,
            mode="markers",
            name="ex-dividend",
            marker=dict(
                symbol="diamond",
                size=9,
                color=_EX_DIVIDEND_COLOR,
                line=dict(width=1, color="#8a6d00"),
            ),
            hovertemplate="ex-dividend<br>%{x}<extra></extra>",
        ),
        row=1,
        col=1,
    )


def _add_weekend_marks(fig: go.Figure, candles: Sequence[Candle]) -> None:
    flags = weekend_flags(candles)
    xs = [
        candle.open_time
        for candle, weekend in zip(candles, flags, strict=True)
        if weekend
    ]
    if not xs:
        return
    ys = [
        candle.low for candle, weekend in zip(candles, flags, strict=True) if weekend
    ]
    fig.add_trace(
        go.Scatter(
            x=xs,
            y=ys,
            mode="markers",
            name="weekend bar",
            marker=dict(symbol="square-open", size=6, color=_WEEKEND_COLOR),
            hovertemplate="weekend bar<br>%{x}<extra></extra>",
        ),
        row=1,
        col=1,
    )


def build_figure(
    candles: Sequence[Candle],
    *,
    ticker: str,
    timeframe: str,
    trades: Sequence[Trade] = (),
    signals: Sequence[Signal] = (),
    ex_bars: Sequence[datetime] = (),
    overlays: Sequence[LineOverlay] = (),
    weekend_marks: bool = True,
    title_note: str = "",
) -> go.Figure:
    """Build the whole figure; an empty series yields a labelled empty chart."""
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=[0.75, 0.25],
    )
    title = f"{ticker} · {timeframe}"
    if title_note:
        title = f"{title} · {title_note}"
    fig.update_layout(
        title=title,
        template="plotly_white",
        hovermode="closest",
        dragmode="pan",
        legend=dict(orientation="h", y=1.02, x=0),
        margin=dict(l=50, r=20, t=80, b=30),
    )
    fig.update_xaxes(rangeslider_visible=False)

    if not candles:
        fig.add_annotation(
            text="no candles for this window",
            x=0.5,
            y=0.5,
            xref="paper",
            yref="paper",
            showarrow=False,
            font=dict(size=16, color="#777777"),
        )
        return fig

    _add_candles(fig, candles)
    _add_overlays(fig, candles, overlays)
    _add_signals(fig, signals)
    _add_trades(fig, trades)
    _add_ex_bars(fig, candles, ex_bars)
    if weekend_marks:
        _add_weekend_marks(fig, candles)

    fig.update_yaxes(title_text="price", row=1, col=1)
    fig.update_yaxes(title_text="volume", row=2, col=1, showgrid=False)
    return fig


def summary_line(
    trades: Sequence[Trade],
    *,
    ticker: str,
    timeframe: str,
    bars: int,
) -> str:
    """One line of facts for the chart title: no chart without its numbers.

    The bps figure is the mean over closed trades, the same statistic
    `portfolio.py` pools, not net profit divided by one notional.
    """
    closed = [trade for trade in trades if trade.pnl_net is not None]
    if not closed:
        return f"{ticker} {timeframe} · {bars} bars · no closed trades"
    net = sum(trade.pnl_net for trade in closed if trade.pnl_net is not None)
    bps_values = [value for value in (trade_bps(t) for t in closed) if value is not None]
    wins = sum(1 for trade in closed if (trade.pnl_net or 0.0) > 0)
    parts = [
        f"{ticker} {timeframe}",
        f"{bars} bars",
        f"{len(closed)} trades",
        f"net {net:+.2f} RUB",
    ]
    if bps_values:
        parts.append(f"{sum(bps_values) / len(bps_values):+.2f} bps")
    parts.append(f"win {wins / len(closed) * 100:.1f}%")
    return " · ".join(parts)


def write_html(fig: go.Figure, path: Path | str, *, offline: bool = False) -> Path:
    """Write the figure as one HTML file with drawing tools enabled.

    `offline=True` embeds plotly.js (~3.5 MB) so the file opens without a
    network; the default loads it from the CDN and keeps the file small.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(
        str(target),
        include_plotlyjs=True if offline else "cdn",
        config=dict(DRAW_CONFIG),
        full_html=True,
    )
    return target
