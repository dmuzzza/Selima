"""H2a strategy: signal admission, engine parity and the live block (ADR-038)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from src.backtest.anomaly_reversal import AnomalyRules, count_trades
from src.market_data.models import Candle
from src.market_data.preparation import prepare_candles
from src.strategies.anomaly_reversal import AnomalyReversalStrategy
from src.strategies.anomaly_reversal.strategy import LiveNotSupportedError
from src.strategies.strategy_registry import get_available_strategies

MSK = ZoneInfo("Europe/Moscow")
RULES = AnomalyRules()


def session_day(day: int, *, start_hour: int = 10, bars: int = 9) -> list[Candle]:
    """One main-session day of quiet bars: 10:00..18:00 MSK, range 0.1, volume 1000."""
    start = datetime(2024, 3, 4, start_hour, 0, tzinfo=MSK) + timedelta(days=day)
    return [
        Candle(
            open_time=start + timedelta(hours=offset),
            open=100.0,
            high=100.05,
            low=99.95,
            close=100.0,
            volume=1000,
        )
        for offset in range(bars)
    ]


def series(days: int = 10, **kwargs) -> list[Candle]:
    candles: list[Candle] = []
    for day in range(days):
        candles.extend(session_day(day, **kwargs))
    return candles


def shock(candles: list[Candle], index: int, *, drop: float = 3.0, volume: int = 10_000) -> None:
    candle = candles[index]
    price = candle.open
    candles[index] = Candle(
        open_time=candle.open_time,
        open=price,
        high=price + 0.02,
        low=price - drop,
        close=price - drop,
        volume=volume,
        candle_source=candle.candle_source,
    )


def make_strategy(config: dict | None = None) -> AnomalyReversalStrategy:
    return AnomalyReversalStrategy("1h", config=config)


# ── registration and the live block ─────────────────────────────────────────


def test_strategy_is_registered() -> None:
    assert "anomaly_reversal" in get_available_strategies()


def test_live_execution_is_blocked() -> None:
    strategy = make_strategy()

    with pytest.raises(LiveNotSupportedError, match="backtest only"):
        strategy.execute_live_trades(orchestrator=None, ticker="SBER", figi="BBG004730N88")


def test_live_block_names_the_reason() -> None:
    strategy = make_strategy()

    with pytest.raises(LiveNotSupportedError) as excinfo:
        strategy.execute_live_trades(orchestrator=None, ticker="SBER", figi="BBG004730N88")

    message = str(excinfo.value)
    assert "time exit" in message
    assert "calendar" in message


def test_the_scheduler_does_not_wire_the_strategy() -> None:
    """The live entry points must not import it, or the block is bypassed."""
    root = Path(__file__).resolve().parents[1]
    for name in ("scheduler.py", "scheduler_notifier.py"):
        source = (root / name).read_text(encoding="utf-8")
        assert "anomaly_reversal" not in source, f"{name} wires anomaly_reversal into live"


# ── signal admission ────────────────────────────────────────────────────────


def test_a_wide_down_bar_on_volume_is_a_signal() -> None:
    candles = series()
    shock(candles, 3 * 9 + 2)  # day 3, 12:00 MSK

    signals = make_strategy().detect_signals(candles)

    assert len(signals) == 1
    signal = signals[0]
    assert signal.signal_type == "BULLISH"
    assert signal.candle_index == 29
    assert signal.metadata["stop_offset"] == pytest.approx(2.0 * 0.1)


def test_the_signal_is_known_at_the_close_of_the_bar() -> None:
    """Entry happens at the open of t+1 and pays exactly that price."""
    candles = series()
    index = 3 * 9 + 2
    shock(candles, index)

    result = make_strategy().run(candles)

    trade = result["trades"][0]
    assert trade.entry_index == index + 1
    assert trade.entry_time == candles[index + 1].open_time
    assert trade.entry_price == pytest.approx(candles[index + 1].open)


def test_future_prices_do_not_change_the_signal_set() -> None:
    """Admission uses metadata of t+1..t+3, never their prices."""
    candles = series()
    index = 3 * 9 + 2
    shock(candles, index)
    base = make_strategy().detect_signals(candles)

    mutated = list(candles)
    for offset in range(1, RULES.hold_bars + 1):
        bar = mutated[index + offset]
        mutated[index + offset] = Candle(
            open_time=bar.open_time,
            open=bar.open * 0.5,
            high=bar.high * 1.5,
            low=bar.low * 0.5,
            close=bar.close * 0.7,
            volume=bar.volume,
            candle_source=bar.candle_source,
        )

    after = make_strategy().detect_signals(mutated)

    assert [s.candle_index for s in after] == [s.candle_index for s in base]


def test_a_dealer_weekend_bar_in_the_window_blocks_the_signal() -> None:
    candles = series()
    index = 3 * 9 + 2
    shock(candles, index)
    bar = candles[index + 2]
    candles[index + 2] = Candle(
        open_time=bar.open_time,
        open=bar.open,
        high=bar.high,
        low=bar.low,
        close=bar.close,
        volume=bar.volume,
        candle_source=2,
    )

    assert make_strategy().detect_signals(candles) == []


def test_a_signal_whose_window_crosses_the_session_end_is_dropped() -> None:
    # The session has 5 bars a day: a signal at the last one has no t+1..t+3.
    candles = series(bars=5)

    for index in range(len(candles)):
        if index % 5 == 0:
            continue
    # 15:00 MSK is the last signal hour; with 5 bars the day ends at 14:00, so
    # place the shock at 14:00 (index 4 of a day) and check it is dropped.
    shock(candles, 3 * 5 + 4)

    assert make_strategy().detect_signals(candles) == []


def test_an_ex_dividend_date_is_excluded() -> None:
    candles = series()
    index = 3 * 9 + 2
    shock(candles, index)
    ex_date = candles[index].open_time.date().isoformat()

    strategy = make_strategy({"ex_dates": [ex_date]})

    assert strategy.detect_signals(candles) == []


def test_too_few_candles_returns_no_signals() -> None:
    strategy = make_strategy()

    assert strategy.detect_signals(series(days=1)) == []
    assert strategy.signals == []


# ── engine parity ───────────────────────────────────────────────────────────


def test_strategy_trades_match_the_counter() -> None:
    """The strategy and the frozen counter must produce the same trades."""
    candles = series(days=20)
    # Several shocks, some inside the hold of the previous one, some on the
    # handover bar: the occupancy rule must agree between both paths.
    for day, hour_index in ((3, 2), (4, 5), (5, 2), (7, 6), (9, 3), (11, 4), (15, 2)):
        shock(candles, day * 9 + hour_index)

    prepared = prepare_candles(candles, min_bars=RULES.min_bars)
    expected = count_trades("TEST", prepared, RULES)

    result = make_strategy().run(candles)
    trades = result["trades"]

    assert len(trades) == len(expected)
    assert [t.entry_index for t in trades] == [t.entry_index for t in expected]
    assert [t.exit_index for t in trades] == [t.exit_index for t in expected]
    assert [t.exit_reason for t in trades] == [t.exit_reason for t in expected]
    assert [t.raw_exit_price for t in trades] == pytest.approx(
        [t.exit_price for t in expected]
    )


def _portfolio_config():
    """Portfolio-shaped config with a percentage pair, as config/portfolio.json has."""
    from types import SimpleNamespace

    parameters = SimpleNamespace(
        tp_percent=2.5,
        sl_percent=2.0,
        describe=lambda: {
            "tp_percent": 2.5,
            "sl_percent": 2.0,
            "position_size_percent": 100.0,
            "allow_short": True,
        },
    )
    return SimpleNamespace(initial_balance=100_000.0, parameters=parameters)


def test_run_pool_matches_a_direct_run() -> None:
    """`evaluate` goes through run_pool: it must not swap the rule for percentages."""
    from types import SimpleNamespace

    from scripts.verdict import run_pool
    from src.backtest.costs import BpsCosts

    candles_by_ticker = {}
    for name in ("AAA", "BBB"):
        candles = series(days=20)
        for day, hour_index in ((3, 2), (5, 5), (8, 3), (12, 2)):
            shock(candles, day * 9 + hour_index)
        candles_by_ticker[name] = candles

    pooled = run_pool(
        candles_by_ticker,
        strategy="anomaly_reversal",
        timeframe="1h",
        config=_portfolio_config(),
        costs_for=lambda ticker: BpsCosts(),
        thresholds=SimpleNamespace(gap_threshold_percent=5.0),
    )

    def fingerprint(trade) -> tuple:
        return (
            trade.entry_time,
            trade.entry_price,
            trade.exit_time,
            trade.exit_price,
            trade.exit_reason,
            trade.pnl_net,
        )

    direct = {
        name: [fingerprint(trade) for trade in make_strategy().run(candles)["trades"]
               if not trade.is_open()]
        for name, candles in candles_by_ticker.items()
    }
    pooled_by_ticker = {
        name: [fingerprint(item.trade) for item in pooled if item.ticker == name]
        for name in candles_by_ticker
    }

    assert pooled_by_ticker == direct
    assert sum(len(trades) for trades in direct.values()) > 0
    # The rule, not the portfolio percentages: no TP exits can appear here.
    assert {item.trade.exit_reason for item in pooled} <= {"TIME", "SL", "SL_CLOSE"}


def test_full_commission_override_charges_exactly_two_sides() -> None:
    """The informational run must charge 0.05% per side, not change the trades."""
    from types import SimpleNamespace

    from config.commissions import COMMISSION_MODE, TRANSACTION_COMMISSION_PERCENT
    from scripts.verdict import run_pool
    from src.backtest.costs import BpsCosts

    assert COMMISSION_MODE != "ALL", "the environment already charges both sides"
    candles_by_ticker = {}
    for name in ("AAA", "BBB"):
        candles = series(days=20)
        for day, hour_index in ((3, 2), (5, 5), (8, 3), (12, 2)):
            shock(candles, day * 9 + hour_index)
        candles_by_ticker[name] = candles

    def pooled(overrides=None):
        return run_pool(
            candles_by_ticker,
            strategy="anomaly_reversal",
            timeframe="1h",
            config=_portfolio_config(),
            costs_for=lambda ticker: BpsCosts(),
            thresholds=SimpleNamespace(gap_threshold_percent=5.0),
            overrides=overrides,
        )

    base = pooled()
    charged = pooled({"commission_mode": "ALL"})

    # Same trades, same prices: only the commission changes.
    assert [item.trade.exit_reason for item in base] == [
        item.trade.exit_reason for item in charged
    ]
    assert [item.trade.entry_price for item in base] == [
        item.trade.entry_price for item in charged
    ]

    expected_bps = 2.0 * TRANSACTION_COMMISSION_PERCENT * 100.0
    for cheap, full in zip(base, charged, strict=True):
        assert cheap.trade.commission_total == pytest.approx(0.0)
        assert full.trade.commission_total > 0.0
        # 0.05% per side on a fully covered long, i.e. 10 bps of the position.
        assert full.bps - cheap.bps == pytest.approx(-expected_bps, rel=0.02)
