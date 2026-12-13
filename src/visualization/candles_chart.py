"""Static candle chart for manual hypothesis work (ADR-039).

One self-contained HTML file instead of a running server: the point is to put a
few windows side by side and draw on them by hand. Layers, all optional except
the candles themselves:

- candles and volume;
- strategy signals (triangles on the signal bar);
- backtest trades (entry, exit, holding line, TP/SL when the levels are finite);
- dividend ex-bars from `config/dividends.json`, applied events only;
- weekend bars: repainted black by default (`weekend_style="black"`), or the old
  open squares (`"markers"`), or hidden (`"none"`); the MSK weekday decides,
  not `candle_source` (ADR-031);
- indicator overlays passed by the caller (`LineOverlay`, ADR-040);
- point layers (`MarkerOverlay`): swing highs and lows as circles, the last,
  unconfirmed swing as an open circle (ADR-041);
- an optional horizontal grid at round prices (`price_levels`), drawn as
  full-width shapes so a level stays put while panning.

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
from src.visualization.swings import Swing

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


@dataclass(frozen=True)
class MarkerOverlay:
    """Point markers over the candles (swing highs/lows, ADR-041).

    The caller decides which points and how they look; the chart module only
    draws them, so the same figure can show any detector without knowing what
    it means.
    """

    name: str
    xs: Sequence[datetime]
    ys: Sequence[float]
    color: str
    symbol: str = "circle"
    size: float = 9
    text: Sequence[str] = ()


@dataclass(frozen=True)
class ChartSeries:
    """One timeframe inside a multi-timeframe figure (ADR-041).

    Only the series of the active dropdown entry is visible; the rest are
    carried in the same file so switching costs no regeneration.
    """

    timeframe: str
    candles: Sequence[Candle]
    markers: Sequence[MarkerOverlay] = ()
    note: str = ""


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
_BLACK_BAR = "#111111"
_GRID_COLOR = "#d9d9d9"

#: Weekend layer styles: `none` hides it, `markers` keeps the old open squares,
#: `black` repaints the weekend candles themselves (the default in the
#: multi-timeframe figure: squares sit on top of the swings and distract).
WEEKEND_STYLES = ("none", "markers", "black")

#: Steps for the horizontal price grid, coarsest last: the automatic step is
#: the finest one that keeps the number of lines at or below the target.
NICE_PRICE_STEPS = (1.0, 2.0, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0, 250.0,
                    500.0, 1000.0, 2000.0, 2500.0, 5000.0)


def price_levels(
    low: float,
    high: float,
    *,
    step: float | None = None,
    max_lines: int = 15,
) -> list[float]:
    """Round price levels between `low` and `high`, both ends included.

    `step=None` picks the finest entry of `NICE_PRICE_STEPS` that yields at most
    `max_lines` lines, so a 3000-ruble stock gets a 250-ruble grid instead of
    3000 unit lines. An explicit `step` is honoured as given (`step=1` gives
    exactly the whole rubles).
    """
    if high <= low:
        return []
    if max_lines < 1:
        raise ValueError(f"max_lines must be >= 1, got {max_lines}")
    if step is None:
        span = high - low
        # `span / step` is the number of intervals; the grid has one line more.
        step = next(
            (
                candidate
                for candidate in NICE_PRICE_STEPS
                if span / candidate <= max_lines - 1
            ),
            NICE_PRICE_STEPS[-1],
        )
    if step <= 0:
        raise ValueError(f"step must be > 0, got {step}")

    levels: list[float] = []
    value = math.ceil(low / step - 1e-9) * step
    while value <= high + 1e-9:
        levels.append(round(value, 10))
        value += step
    return levels


def _price_grid_shapes(levels: Sequence[float]) -> list[dict]:
    """Full-width horizontal lines: `xref=paper` survives panning and zooming."""
    return [
        dict(
            type="line",
            xref="paper",
            x0=0.0,
            x1=1.0,
            yref="y",
            y0=level,
            y1=level,
            line=dict(color=_GRID_COLOR, width=0.8),
            layer="below",
        )
        for level in levels
    ]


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


def _add_markers(fig: go.Figure, marker: MarkerOverlay) -> None:
    """Point layer over the candles; empty layers are skipped."""
    if not marker.xs:
        return
    fig.add_trace(
        go.Scatter(
            x=list(marker.xs),
            y=list(marker.ys),
            mode="markers",
            name=marker.name,
            marker=dict(symbol=marker.symbol, size=marker.size, color=marker.color),
            text=list(marker.text) or None,
            hoverinfo="text" if marker.text else "y+x",
        ),
        row=1,
        col=1,
    )


def swing_markers(swings: Sequence[Swing]) -> list[MarkerOverlay]:
    """Two marker layers for the swings: highs above, lows below (ADR-041).

    A provisional swing (the last one, not yet confirmed by bars to the right)
    is drawn with an open symbol, so the eye does not treat it as settled.
    """
    layers: list[MarkerOverlay] = []
    for kind, name, color in (
        ("high", "swing high", _SHORT_COLOR),
        ("low", "swing low", _LONG_COLOR),
    ):
        selected = [swing for swing in swings if swing.kind == kind]
        confirmed = [swing for swing in selected if not swing.provisional]
        provisional = [swing for swing in selected if swing.provisional]
        if confirmed:
            layers.append(
                MarkerOverlay(
                    name=name,
                    xs=[swing.time for swing in confirmed],
                    ys=[swing.price for swing in confirmed],
                    color=color,
                    symbol="circle",
                    size=9,
                    text=[f"{name} {swing.price:.2f}" for swing in confirmed],
                )
            )
        if provisional:
            layers.append(
                MarkerOverlay(
                    name=f"{name} provisional",
                    xs=[swing.time for swing in provisional],
                    ys=[swing.price for swing in provisional],
                    color=color,
                    symbol="circle-open",
                    size=12,
                    text=[
                        f"{name} {swing.price:.2f} (provisional)" for swing in provisional
                    ],
                )
            )
    return layers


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


def _add_weekend_candles(fig: go.Figure, candles: Sequence[Candle]) -> None:
    """Repaint weekend candles black instead of stacking markers on them.

    A candlestick trace has one colour pair, so the weekend bars go into their
    own trace and every other bar is `None`: Plotly skips those slots.
    """
    flags = weekend_flags(candles)
    if not any(flags):
        return

    def keep(values: Sequence[float]) -> list[float | None]:
        return [value if flag else None for value, flag in zip(values, flags, strict=True)]

    fig.add_trace(
        go.Candlestick(
            x=[candle.open_time if flag else None for candle, flag in zip(candles, flags, strict=True)],
            open=keep([candle.open for candle in candles]),
            high=keep([candle.high for candle in candles]),
            low=keep([candle.low for candle in candles]),
            close=keep([candle.close for candle in candles]),
            name="weekend bar",
            increasing=dict(fillcolor=_BLACK_BAR, line=dict(color=_BLACK_BAR, width=0.5)),
            decreasing=dict(fillcolor=_BLACK_BAR, line=dict(color=_BLACK_BAR, width=0.5)),
            showlegend=False,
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
    markers: Sequence[MarkerOverlay] = (),
    weekend_style: str = "markers",
    price_grid: bool = False,
    price_grid_step: float | None = None,
    max_price_lines: int = 15,
    title_note: str = "",
) -> go.Figure:
    """Build the whole figure; an empty series yields a labelled empty chart."""
    if weekend_style not in WEEKEND_STYLES:
        raise ValueError(
            f"weekend_style must be one of {', '.join(WEEKEND_STYLES)}, got {weekend_style!r}"
        )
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
    if weekend_style == "black":
        _add_weekend_candles(fig, candles)
    elif weekend_style == "markers":
        _add_weekend_marks(fig, candles)
    _add_overlays(fig, candles, overlays)
    for marker in markers:
        _add_markers(fig, marker)
    _add_signals(fig, signals)
    _add_trades(fig, trades)
    _add_ex_bars(fig, candles, ex_bars)
    if price_grid:
        fig.update_layout(
            shapes=_price_grid_shapes(
                price_levels(
                    min(candle.low for candle in candles),
                    max(candle.high for candle in candles),
                    step=price_grid_step,
                    max_lines=max_price_lines,
                )
            )
        )

    fig.update_yaxes(title_text="price", row=1, col=1)
    fig.update_yaxes(title_text="volume", row=2, col=1, showgrid=False)
    return fig


def _series_title(ticker: str, series: ChartSeries) -> str:
    title = f"{ticker} · {series.timeframe} · {len(series.candles)} bars"
    return f"{title} · {series.note}" if series.note else title


def build_multi_figure(
    series: Sequence[ChartSeries],
    *,
    ticker: str,
    weekend_style: str = "black",
    price_grid: bool = True,
    price_grid_step: float | None = None,
    max_price_lines: int = 15,
) -> go.Figure:
    """One figure carrying several timeframes, switched by a dropdown (ADR-041).

    Only the first series is visible on load; the others sit in the same HTML as
    hidden traces, so switching costs no regeneration. The module stays pure:
    every series is passed in already prepared.

    The price grid is a set of `shape` lines, not traces: `xref=paper` keeps a
    level drawn across the whole plot while panning. Shapes cannot be toggled by
    trace visibility, so each dropdown button carries its own `shapes` list.
    """
    if not series:
        raise ValueError("at least one series is required")
    if weekend_style not in WEEKEND_STYLES:
        raise ValueError(
            f"weekend_style must be one of {', '.join(WEEKEND_STYLES)}, got {weekend_style!r}"
        )

    grid_shapes: list[list[dict]] = []
    for item in series:
        if not price_grid or not item.candles:
            grid_shapes.append([])
            continue
        grid_shapes.append(
            _price_grid_shapes(
                price_levels(
                    min(candle.low for candle in item.candles),
                    max(candle.high for candle in item.candles),
                    step=price_grid_step,
                    max_lines=max_price_lines,
                )
            )
        )

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=[0.75, 0.25],
    )
    fig.update_layout(
        title=_series_title(ticker, series[0]),
        template="plotly_white",
        hovermode="closest",
        dragmode="pan",
        legend=dict(orientation="h", y=1.02, x=0),
        margin=dict(l=50, r=20, t=80, b=30),
        shapes=grid_shapes[0],
    )
    fig.update_xaxes(rangeslider_visible=False)

    owner: list[int] = []
    for position, item in enumerate(series):
        active = position == 0
        start = len(fig.data)
        _add_candles(fig, item.candles)
        if weekend_style == "black":
            _add_weekend_candles(fig, item.candles)
        elif weekend_style == "markers":
            _add_weekend_marks(fig, item.candles)
        for marker in item.markers:
            _add_markers(fig, marker)
        owner.extend([position] * (len(fig.data) - start))

        # Candle and volume layers are structural: no legend entry per
        # timeframe. Marker layers share one legend group across timeframes,
        # so a click hides them in every timeframe at once.
        for index in range(start, len(fig.data)):
            trace = fig.data[index]
            trace.visible = active
            if trace.name in ("OHLC", "Volume", "weekend bar"):
                trace.showlegend = False
            else:
                trace.legendgroup = trace.name
                trace.showlegend = position == 0

    buttons = [
        dict(
            label=item.timeframe,
            method="update",
            args=[
                {"visible": [index == position for index in owner]},
                {
                    "title": {"text": _series_title(ticker, item)},
                    "xaxis.autorange": True,
                    "yaxis.autorange": True,
                    "shapes": grid_shapes[position],
                },
            ],
        )
        for position, item in enumerate(series)
    ]
    fig.update_layout(
        updatemenus=[
            dict(
                type="dropdown",
                direction="down",
                x=1.0,
                y=1.16,
                xanchor="right",
                yanchor="top",
                showactive=True,
                active=0,
                buttons=buttons,
            )
        ]
    )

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
