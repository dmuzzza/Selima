"""Instrument config: `enabled` semantics, FIGI resolution, additive writes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from scripts import evaluate, fetch_dividends, pnl_baseline, verdict, walk_forward
from scripts.tickers_figi_table import (
    add_missing,
    bump_version,
    check_existing,
    resolve_tickers,
)


def write_instruments(path: Path, entries: list[dict]) -> Path:
    payload = {"version": "1.0", "instruments": entries}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def entry(figi: str, ticker: str, *, enabled: bool, timeframes: list[str]) -> dict:
    return {"figi": figi, "ticker": ticker, "enabled": enabled, "timeframes": timeframes}


def share(
    figi: str,
    ticker: str,
    class_code: str = "TQBR",
    *,
    tradeable: bool = True,
    buyable: bool = True,
    sellable: bool = True,
    liquid: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        figi=figi,
        ticker=ticker,
        class_code=class_code,
        name=f"{ticker} name",
        api_trade_available_flag=tradeable,
        buy_available_flag=buyable,
        sell_available_flag=sellable,
        liquidity_flag=liquid,
    )


def test_disabled_ticker_is_hidden_from_reports_and_visible_to_research(
    tmp_path: Path,
) -> None:
    """`enabled: false` keeps a paper out of comparable reports, not out of research.

    The reports (walk_forward, pnl_baseline) iterate the file and would silently
    gain new tickers, so their totals would stop being comparable. The research
    scripts look a ticker up by name and must find it, otherwise the widened
    universe cannot be loaded or checked.
    """
    path = write_instruments(
        tmp_path / "instruments.json",
        [
            entry("FIGI_ON", "ON", enabled=True, timeframes=["1h", "4h", "1d"]),
            entry("FIGI_OFF", "OFF", enabled=False, timeframes=["1d"]),
        ],
    )

    assert {item["ticker"] for item in walk_forward.load_instruments(path)} == {"ON"}
    assert {item["ticker"] for item in pnl_baseline.load_instruments(path)} == {"ON"}

    assert set(verdict.load_instruments(path)) == {"ON", "OFF"}
    assert set(fetch_dividends.load_instruments(path)) == {"ON", "OFF"}
    # `evaluate` does not have its own loader: it reuses the verdict one.
    assert evaluate.load_instruments is verdict.load_instruments


def test_project_config_has_no_duplicate_tickers_or_figis() -> None:
    payload = json.loads(Path("config/instruments.json").read_text(encoding="utf-8"))
    instruments = payload["instruments"]
    tickers = [item["ticker"] for item in instruments]
    figis = [item["figi"] for item in instruments]
    assert len(tickers) == len(set(tickers))
    assert len(figis) == len(set(figis))


def test_resolve_takes_the_single_share_in_the_expected_class() -> None:
    shares = [share("F1", "AAA"), share("F2", "AAA", class_code="TQTF")]

    result = resolve_tickers(["AAA"], shares)

    assert result.ok
    assert result.resolved["AAA"]["figi"] == "F1"
    assert result.resolved["AAA"]["class_code"] == "TQBR"


def test_two_shares_in_the_same_class_are_an_error() -> None:
    shares = [share("F1", "AAA"), share("F2", "AAA")]

    result = resolve_tickers(["AAA"], shares)

    assert not result.ok
    assert "ambiguous" in result.problems["AAA"]


def test_only_other_class_codes_are_an_error() -> None:
    shares = [share("F2", "AAA", class_code="TQTF")]

    result = resolve_tickers(["AAA"], shares)

    assert not result.ok
    assert "no share in TQBR" in result.problems["AAA"]
    assert "TQTF/F2" in result.problems["AAA"]


def test_not_tradeable_via_api_is_an_error() -> None:
    result = resolve_tickers(["AAA"], [share("F1", "AAA", tradeable=False)])

    assert not result.ok
    assert "not tradeable" in result.problems["AAA"]


def test_suspended_buy_or_sell_is_a_warning_not_a_failure() -> None:
    result = resolve_tickers(["AAA"], [share("F1", "AAA", buyable=False)])

    assert result.ok
    assert result.resolved["AAA"]["figi"] == "F1"
    assert "AAA" in result.warnings


def test_existing_figi_must_resolve_to_the_same_ticker() -> None:
    shares = [share("F1", "AAA")]

    assert check_existing({"AAA": {"figi": "F1"}}, shares) == {}
    assert "belongs to AAA" in check_existing({"BBB": {"figi": "F1"}}, shares)["BBB"]
    assert "is not in shares()" in check_existing({"AAA": {"figi": "F9"}}, shares)["AAA"]


def test_add_missing_keeps_existing_entries_and_is_idempotent() -> None:
    payload: dict = {
        "version": "1.0",
        "instruments": [entry("F1", "AAA", enabled=True, timeframes=["1h", "4h", "1d"])],
    }
    resolved = {"AAA": {"figi": "F1"}, "BBB": {"figi": "F2"}}

    added = add_missing(
        payload, resolved, timeframes=["1d"], today="2026-11-15T00:00:00Z"
    )

    assert added == ["BBB"]
    assert payload["instruments"][0] == entry(
        "F1", "AAA", enabled=True, timeframes=["1h", "4h", "1d"]
    )
    assert payload["instruments"][1] == entry(
        "F2", "BBB", enabled=False, timeframes=["1d"]
    )
    assert payload["version"] == "1.1"
    assert payload["last_updated"] == "2026-11-15T00:00:00Z"

    assert add_missing(payload, resolved, timeframes=["1d"], today="later") == []
    assert len(payload["instruments"]) == 2
    assert payload["version"] == "1.1"


def test_bump_version_only_touches_major_minor() -> None:
    assert bump_version("1.0") == "1.1"
    assert bump_version("2.9") == "2.10"
    assert bump_version("v1") == "v1"
    assert bump_version("") == ""
