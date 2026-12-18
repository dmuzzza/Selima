"""Volume split by trade direction: model defaults, SDK mapping, DB write path."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from src.brokers.sdk_broker import TinkoffSDKBroker
from src.market_data.history_manager import HistoryManager
from src.market_data.models import Candle
from src.market_data.timeframe import Timeframe

START = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)


def quotation(units: int, nano: int = 0) -> SimpleNamespace:
    return SimpleNamespace(units=units, nano=nano)


def make_candle(**overrides: object) -> Candle:
    fields: dict[str, object] = {
        "open_time": START,
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 1000,
    }
    fields.update(overrides)
    return Candle(**fields)  # type: ignore[arg-type]


def test_candle_defaults_keep_volume_split_optional() -> None:
    candle = make_candle()

    assert candle.volume_buy is None
    assert candle.volume_sell is None


def test_sdk_broker_reads_volume_split(monkeypatch: object) -> None:
    raw = SimpleNamespace(
        time=START,
        open=quotation(100),
        high=quotation(101),
        low=quotation(99),
        close=quotation(100),
        volume=1000,
        volume_buy=700,
        volume_sell=300,
        is_complete=True,
        candle_source=1,
    )

    class FakeClient:
        def __init__(self, token: str) -> None:
            self.token = token

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get_all_candles(self, **kwargs: object) -> list[SimpleNamespace]:
            return [raw]

    monkeypatch.setattr("src.brokers.sdk_broker.Client", FakeClient)  # type: ignore[attr-defined]
    broker = TinkoffSDKBroker("token")

    candles = broker.get_candles("FIGI", Timeframe.H1, START, START + timedelta(hours=1))

    assert len(candles) == 1
    assert candles[0].volume_buy == 700
    assert candles[0].volume_sell == 300


def test_sdk_broker_keeps_missing_volume_split_as_none(monkeypatch: object) -> None:
    raw = SimpleNamespace(
        time=START,
        open=quotation(100),
        high=quotation(101),
        low=quotation(99),
        close=quotation(100),
        volume=1000,
        is_complete=True,
        candle_source=1,
    )

    class FakeClient:
        def __init__(self, token: str) -> None:
            self.token = token

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get_all_candles(self, **kwargs: object) -> list[SimpleNamespace]:
            return [raw]

    monkeypatch.setattr("src.brokers.sdk_broker.Client", FakeClient)  # type: ignore[attr-defined]
    broker = TinkoffSDKBroker("token")

    candles = broker.get_candles("FIGI", Timeframe.H1, START, START + timedelta(hours=1))

    assert candles[0].volume_buy is None
    assert candles[0].volume_sell is None


def test_zero_split_with_nonzero_volume_is_stored_as_none() -> None:
    # The API sends 0/0 for bars older than 2025-01-03 while volume is non-zero.
    assert TinkoffSDKBroker._split_volumes(1000, 0, 0) == (None, None)


def test_zero_split_on_a_zero_volume_bar_stays_zero() -> None:
    assert TinkoffSDKBroker._split_volumes(0, 0, 0) == (0, 0)


def test_filled_split_is_returned_as_is() -> None:
    assert TinkoffSDKBroker._split_volumes(1000, 700, 300) == (700, 300)


class RecordingSession:
    """Captures the rows handed to the UPSERT statement."""

    def __init__(self) -> None:
        self.rows: list[dict[str, object]] = []

    def execute(self, sql: object, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def make_manager(session: RecordingSession) -> HistoryManager:
    manager = HistoryManager.__new__(HistoryManager)
    manager._cache = {}
    manager.Session = lambda: session  # type: ignore[assignment]
    return manager


def test_save_passes_volume_split_to_the_upsert() -> None:
    session = RecordingSession()
    manager = make_manager(session)
    candle = make_candle(volume_buy=700, volume_sell=300)

    manager._save_candles_to_db("FIGI", "TEST", Timeframe.H1, [candle])

    assert session.rows[0]["volume_buy"] == 700
    assert session.rows[0]["volume_sell"] == 300


def test_timezone_conversion_keeps_volume_split() -> None:
    candle = make_candle(volume_buy=700, volume_sell=300)

    converted = HistoryManager._convert_utc_to_msk([candle])

    assert converted[0].volume_buy == 700
    assert converted[0].volume_sell == 300
