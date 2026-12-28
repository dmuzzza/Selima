"""Split-take report: metrics, breakdowns, features and the dashboard shell."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.backtest.split_report import (
    TradeRow,
    build_row,
    by_month,
    by_ticker,
    by_ticker_timeframe,
    by_timeframe,
    by_year,
    exit_breakdown,
    feature_compare,
    stop_kind,
    summarize,
)
from src.market_data.models import Candle
from src.strategies.base_strategy import PartialExit, Signal, Trade
from src.visualization.split_dashboard import render_dashboard

BASE = datetime(2024, 1, 5, 10, 0)


def row(
    pnl: float,
    *,
    ticker: str = "SBER",
    timeframe: str = "1h",
    exit_time: datetime | None = None,
    takes: int = 0,
    stop_kind_value: str = "SL",
    in_zone: bool = False,
    weekday: int = 0,
) -> TradeRow:
    moment = exit_time or BASE + timedelta(days=1)
    return TradeRow(
        ticker=ticker,
        timeframe=timeframe,
        variant="split",
        direction="LONG",
        entry_time=moment - timedelta(hours=2),
        exit_time=moment,
        entry_price=100.0,
        pnl_net=pnl,
        pnl_gross=pnl + 10.0,
        pnl_price=pnl + 20.0,
        exit_reason="TP" if pnl > 0 else "SL",
        stop_kind=stop_kind_value,
        bars_held=3,
        takes=takes,
        stop_distance_pct=0.5,
        cap_distance_pct=None,
        confirm_age_bars=10,
        level_members=2,
        in_zone=in_zone,
        zone_width_pct=None,
        atr_pct=0.7,
        volume_ratio=5.0,
        break_strength_pct=0.4,
        hour=10,
        weekday=weekday,
    )


def test_summary_pools_wins_losses_and_takes() -> None:
    rows = [row(100.0, takes=3), row(-50.0, takes=0), row(-50.0, takes=1)]

    summary = summarize(rows)

    assert summary.trades == 3
    assert summary.wins == 1
    assert summary.win_rate == pytest.approx(100.0 / 3)
    assert summary.net == pytest.approx(0.0)
    assert summary.profit_factor == pytest.approx(1.0)
    assert summary.expectancy == pytest.approx(0.0)
    assert summary.takes == (2, 1, 1)


def test_max_drawdown_follows_the_exit_order() -> None:
    rows = [
        row(100.0, exit_time=BASE),
        row(-250.0, exit_time=BASE + timedelta(days=1)),
        row(50.0, exit_time=BASE + timedelta(days=2)),
    ]

    summary = summarize(rows)

    assert summary.max_drawdown == pytest.approx(-250.0)


def test_breakdowns_group_by_exit_time_and_ticker() -> None:
    rows = [
        row(10.0, ticker="SBER", exit_time=datetime(2024, 1, 5, 12, 0)),
        row(20.0, ticker="GAZP", exit_time=datetime(2024, 2, 5, 12, 0), timeframe="4h"),
        row(-30.0, ticker="SBER", exit_time=datetime(2025, 2, 5, 12, 0)),
    ]

    assert [month.month for month in by_month(rows)] == ["2024-01", "2024-02", "2025-02"]
    assert [year for year, _ in by_year(rows)] == [2024, 2025]
    assert [ticker for ticker, _ in by_ticker(rows)] == ["GAZP", "SBER"]
    assert [tf for tf, _ in by_timeframe(rows)] == ["1h", "4h"]
    pairs = [(ticker, tf) for ticker, tf, _ in by_ticker_timeframe(rows)]
    assert pairs == [("GAZP", "4h"), ("SBER", "1h")]


def test_exit_breakdown_counts_kinds() -> None:
    rows = [row(10.0, stop_kind_value="TP"), row(-5.0, stop_kind_value="SL")]

    breakdown = {kind: count for kind, count, _ in exit_breakdown(rows)}

    assert breakdown == {"TP": 1, "SL": 1}


def test_stop_kind_reads_the_last_partial() -> None:
    def trade(price: float, entry: float = 100.0) -> Trade:
        partial = PartialExit(
            index=3,
            time=BASE,
            raw_price=price,
            price=price,
            exit_type="SL",
            reason="SL",
            fraction=0.33,
        )
        return Trade(
            trade_id=1,
            entry_time=BASE,
            entry_index=1,
            entry_price=entry,
            signal_type="BULLISH",
            tp_level=101.0,
            sl_level=99.0,
            quantity=1.0,
            exit_time=BASE + timedelta(hours=1),
            exit_price=price,
            exit_type="SL",
            exit_reason="SL",
            raw_entry_price=entry,
            partials=[partial],
        )

    assert stop_kind(trade(100.0)) == "BE"
    assert stop_kind(trade(100.5)) == "LOCK"
    assert stop_kind(trade(98.0)) == "SL"

    flat = trade(101.0)
    flat.partials = []
    flat.exit_reason = "TP"
    assert stop_kind(flat) == "TP"


def candle(index: int, close: float, volume: int = 100) -> Candle:
    return Candle(
        open_time=BASE + timedelta(hours=index),
        open=close,
        high=close + 0.5,
        low=close - 0.5,
        close=close,
        volume=volume,
    )


def signal_for(break_index: int) -> Signal:
    return Signal(
        timestamp=BASE + timedelta(hours=break_index),
        candle_index=break_index,
        signal_type="BULLISH",
        price=100.0,
        metadata={
            "level_price": 99.5,
            "level_members": 3,
            "confirm_index": break_index - 40,
            "stop_price": 98.0,
            "tp_percent": 1.5,
            "tp_cap": None,
            "tp_percents": [0.5, 1.0, 1.5],
            "stop_lock_pct": 0.3,
        },
    )


def closed_trade(break_index: int) -> Trade:
    return Trade(
        trade_id=1,
        entry_time=BASE + timedelta(hours=break_index + 1),
        entry_index=break_index + 1,
        entry_price=100.0,
        signal_type="BULLISH",
        tp_level=101.5,
        sl_level=98.0,
        quantity=1.0,
        exit_time=BASE + timedelta(hours=break_index + 4),
        exit_index=break_index + 4,
        exit_price=101.5,
        exit_type="TP",
        exit_reason="TP",
        raw_entry_price=100.0,
        pnl_net=1200.0,
        pnl_gross=1250.0,
    )


def test_features_are_known_at_the_entry_bar() -> None:
    candles = [candle(index, 100.0 + index * 0.1, volume=100 + index) for index in range(60)]
    break_index = 50
    trade = closed_trade(break_index)
    signal = signal_for(break_index)

    known = build_row(trade, signal, candles, ticker="SBER", timeframe="1h", variant="split")

    # Rewrite everything after the break bar: the features must not move.
    changed = list(candles)
    for index in range(break_index + 1, len(changed)):
        changed[index] = candle(index, 500.0, volume=9999)
    later = build_row(trade, signal, changed, ticker="SBER", timeframe="1h", variant="split")

    assert known == later
    assert known.atr_pct == pytest.approx(
        sum(
            max(
                candles[index].high - candles[index].low,
                abs(candles[index].high - candles[index - 1].close),
                abs(candles[index].low - candles[index - 1].close),
            )
            for index in range(break_index - 13, break_index + 1)
        )
        / 14
        / candles[break_index].close
        * 100.0
    )
    assert known.volume_ratio == pytest.approx(
        candles[break_index].volume
        / (sum(item.volume for item in candles[break_index - 20 : break_index]) / 20)
    )
    assert known.confirm_age_bars == 40
    assert known.stop_distance_pct == pytest.approx(2.0)


def test_feature_compare_marks_a_flag_that_separates_losses() -> None:
    wins = [row(100.0, in_zone=False) for _ in range(50)]
    losses = [row(-100.0, in_zone=True) for _ in range(50)]

    features = {item.name: item for item in feature_compare(wins + losses)}

    assert features["in_zone"].lift > 1.0
    assert features["in_zone"].z > 2.0
    assert features["in_zone"].win_value == pytest.approx(0.0)
    assert features["in_zone"].loss_value == pytest.approx(1.0)


def test_feature_compare_skips_post_entry_fields() -> None:
    rows = [row(100.0), row(-100.0), row(50.0), row(-20.0)]

    names = {item.name for item in feature_compare(rows)}

    assert "bars_held" not in names
    assert "stop_distance_pct" in names
    assert "confirm_age_bars" in names


def test_dashboard_embeds_the_payload() -> None:
    payload = {
        "meta": {
            "tickers": ["SBER"],
            "timeframes": ["1h"],
            "commission_mode": "ALL",
            "costs": "disabled",
            "slices": [],
            "audit_bars": 10,
            "audit_prefixes": 2,
        },
        "variants": {},
        "audit": [],
    }

    html = render_dashboard(payload)

    assert '<script id="payload" type="application/json">' in html
    assert '"commission_mode": "ALL"' in html
    assert "__PAYLOAD__" not in html
    assert "svgBar" in html
