"""Universe quality: rules (a)-(c), the 2-sigma limit of rule (b), marks."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from src.backtest.dividends import APPLIED, NO_GAP_MATCH, ResolvedDividend
from src.backtest.event_study import load_power_universe, universe_sha256
from src.backtest.universe_quality import (
    QualityThresholds,
    assess_ticker,
    assess_universe,
    daily_sigma_percent,
    large_moves,
    load_quality_thresholds,
    render_markdown,
    series_gaps,
    universe_payload,
)
from src.market_data.models import Candle

START = datetime(2020, 1, 3, tzinfo=UTC)


def thresholds(
    *,
    min_events: int = 2,
    min_bars: int = 250,
    min_applied_share: float = 0.6,
    expected_gap_sigma_multiplier: float = 2.0,
    large_move_percent: float = 20.0,
    max_gap_days: int = 20,
    warn_applied_share: float = 0.8,
) -> QualityThresholds:
    """The production thresholds; a test overrides one value at a time."""
    return QualityThresholds(
        min_events=min_events,
        min_bars=min_bars,
        min_applied_share=min_applied_share,
        expected_gap_sigma_multiplier=expected_gap_sigma_multiplier,
        large_move_percent=large_move_percent,
        max_gap_days=max_gap_days,
        warn_applied_share=warn_applied_share,
        version="11",
        source="validation.json",
    )


def flat_candles(count: int, *, price: float = 100.0, step: float = 0.0) -> list[Candle]:
    """A series with a small deterministic drift; no event is looked at."""
    candles: list[Candle] = []
    for index in range(count):
        value = price + index * step
        candles.append(
            Candle(
                open_time=START + timedelta(days=index),
                open=value,
                high=value * 1.001,
                low=value * 0.999,
                close=value,
                volume=1000,
            )
        )
    return candles


def event(
    status: str,
    *,
    last_buy: date = date(2021, 6, 1),
    expected: float = 5.0,
    ticker: str = "AAA",
) -> ResolvedDividend:
    return ResolvedDividend(
        ticker=ticker,
        last_buy_date=last_buy,
        dividend_gross=5.0,
        status=status,
        source="api",
        expected_gap_percent=expected,
        drop_percent=expected if status == APPLIED else 0.0,
    )


def test_rule_a_excludes_a_ticker_with_one_event() -> None:
    candles = flat_candles(300)
    quality = assess_ticker("AAA", candles, [event(APPLIED)], thresholds())

    assert quality.excluded
    assert quality.reasons[0].startswith("(a)")


def test_rule_c_excludes_a_short_series() -> None:
    candles = flat_candles(100)
    quality = assess_ticker(
        "AAA", candles, [event(APPLIED), event(NO_GAP_MATCH)], thresholds()
    )

    assert quality.excluded
    assert any(reason.startswith("(c)") for reason in quality.reasons)


def test_rule_b_counts_only_events_above_two_sigma() -> None:
    """A small payout must not decide rule (b): it fails on noise, not on the calendar.

    The eligible events are all applied, so the ticker passes even though two
    small-payout events did not match the price.
    """
    candles = flat_candles(300, step=1.0)
    sigma = daily_sigma_percent(candles)
    assert sigma is not None
    small = sigma * 0.5  # expected gap below 2 sigma
    events = [
        event(APPLIED, expected=sigma * 4.0),
        event(APPLIED, expected=sigma * 3.0),
        event(NO_GAP_MATCH, expected=small),
        event(NO_GAP_MATCH, expected=small),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.eligible == 2
    assert quality.applied_in_eligible == 2
    assert quality.applied_share == 1.0
    assert not quality.excluded


def test_rule_b_excludes_when_eligible_events_do_not_match() -> None:
    candles = flat_candles(300, step=1.0)
    sigma = daily_sigma_percent(candles)
    assert sigma is not None
    events = [
        event(APPLIED, expected=sigma * 4.0),
        event(NO_GAP_MATCH, expected=sigma * 5.0),
        event(NO_GAP_MATCH, expected=sigma * 6.0),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.eligible == 3
    assert quality.applied_share is not None
    assert quality.applied_share < 0.6
    assert any(reason.startswith("(b)") for reason in quality.reasons)


def test_rule_b_is_not_applicable_without_a_large_enough_event() -> None:
    """No event above the limit: the calendar cannot be judged, so no exclusion."""
    candles = flat_candles(300, step=1.0)
    sigma = daily_sigma_percent(candles)
    assert sigma is not None
    events = [
        event(NO_GAP_MATCH, expected=sigma * 0.3),
        event(NO_GAP_MATCH, expected=sigma * 0.4),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.eligible == 0
    assert quality.applied_share is None
    assert not quality.excluded
    assert any("not applicable" in note for note in quality.notes)


def test_applied_share_between_thresholds_is_marked_not_excluded() -> None:
    candles = flat_candles(300, step=1.0)
    sigma = daily_sigma_percent(candles)
    assert sigma is not None
    events = [
        event(APPLIED, expected=sigma * 4.0),
        event(APPLIED, expected=sigma * 4.0),
        event(NO_GAP_MATCH, expected=sigma * 4.0),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.applied_share is not None
    assert 0.6 <= quality.applied_share < 0.8
    assert not quality.excluded
    assert any("between" in note for note in quality.notes)


def test_out_of_history_and_future_events_do_not_count_as_observations() -> None:
    candles = flat_candles(300)
    events = [
        ResolvedDividend(
            ticker="AAA",
            last_buy_date=date(2019, 1, 1),
            dividend_gross=5.0,
            status="out_of_history",
            source="api",
        ),
        ResolvedDividend(
            ticker="AAA",
            last_buy_date=date(2030, 1, 1),
            dividend_gross=5.0,
            status="future",
            source="api",
        ),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.events_total == 2
    assert quality.events_in_history == 0
    assert quality.out_of_history == 1
    assert quality.future == 1
    assert quality.excluded


def test_unconfirmed_years_are_reported_not_invented() -> None:
    candles = flat_candles(400)  # 2020-01-03 .. 2021-02-05
    events = [event(APPLIED, last_buy=date(2020, 6, 1)), event(APPLIED, last_buy=date(2020, 9, 1))]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert 2021 in quality.unconfirmed_years
    assert 2020 not in quality.unconfirmed_years
    assert any("unconfirmed" in note for note in quality.notes)


def test_large_move_flags_both_gap_and_close_to_close() -> None:
    candles = flat_candles(10)
    # A split-like drop: the open and the close are both far below the previous close.
    broken = candles[5]
    candles[5] = Candle(
        open_time=broken.open_time,
        open=broken.open * 0.5,
        high=broken.high * 0.5,
        low=broken.low * 0.5,
        close=broken.close * 0.5,
        volume=broken.volume,
    )

    moves = large_moves(candles, 20.0)

    kinds = {(move.kind, move.open_time) for move in moves}
    assert ("gap", candles[5].open_time) in kinds
    assert ("close_to_close", candles[5].open_time) in kinds
    assert all(move.split_like for move in moves if move.kind == "gap")


def test_a_two_to_one_split_is_marked_as_split_like() -> None:
    """SFIN 2025-12-25 looks like this: open lands on half of the previous close."""
    candles = flat_candles(10)
    broken = candles[5]
    candles[5] = Candle(
        open_time=broken.open_time,
        open=broken.close * 0.517,
        high=broken.close * 0.53,
        low=broken.close * 0.5,
        close=broken.close * 0.52,
        volume=broken.volume,
    )

    quality = assess_ticker(
        "AAA", candles, [event(APPLIED), event(APPLIED)], thresholds()
    )

    assert any(move.split_like for move in quality.large_moves)
    assert any("split-like" in note for note in quality.notes)


def test_a_plain_crash_is_not_split_like() -> None:
    candles = flat_candles(10)
    broken = candles[5]
    candles[5] = Candle(
        open_time=broken.open_time,
        open=broken.close * 0.72,
        high=broken.close * 0.74,
        low=broken.close * 0.68,
        close=broken.close * 0.70,
        volume=broken.volume,
    )

    moves = large_moves(candles, 20.0)

    assert moves
    assert not any(move.split_like for move in moves)


def test_large_move_is_marked_in_the_ticker_quality() -> None:
    candles = flat_candles(300)
    broken = candles[100]
    candles[100] = Candle(
        open_time=broken.open_time,
        open=broken.open * 2.0,
        high=broken.high * 2.0,
        low=broken.low * 2.0,
        close=broken.close * 2.0,
        volume=broken.volume,
    )

    quality = assess_ticker(
        "AAA", candles, [event(APPLIED), event(APPLIED)], thresholds()
    )

    assert quality.large_moves
    assert any("daily move" in note for note in quality.notes)
    assert not quality.excluded


def test_series_gap_over_the_limit_is_marked_not_excluded() -> None:
    candles = flat_candles(400)
    kept = [candle for candle in candles if candle.open_time < START + timedelta(days=100)]
    kept += [
        candle for candle in candles if candle.open_time >= START + timedelta(days=200)
    ]

    gaps = series_gaps(kept)
    quality = assess_ticker("AAA", kept, [event(APPLIED), event(APPLIED)], thresholds())

    assert gaps[0][0] >= 100
    assert quality.bars == 300
    assert quality.max_gap_days >= 100
    assert not quality.excluded
    assert any("series gap" in note for note in quality.notes)


def test_assess_universe_keeps_the_input_order_and_splits_the_list() -> None:
    candles = {
        "AAA": flat_candles(300),
        "BBB": flat_candles(100),
        "CCC": flat_candles(300),
    }
    events = [
        event(APPLIED, ticker="AAA"),
        event(APPLIED, ticker="AAA"),
        event(APPLIED, ticker="BBB"),
        event(APPLIED, ticker="BBB"),
        event(APPLIED, ticker="CCC"),
        event(APPLIED, ticker="CCC"),
    ]

    report = assess_universe(candles, events, thresholds())

    assert [item.ticker for item in report.tickers] == ["AAA", "BBB", "CCC"]
    assert report.kept == ("AAA", "CCC")
    assert [item.ticker for item in report.excluded] == ["BBB"]


def test_markdown_reports_rules_exclusions_and_marks() -> None:
    candles = {"AAA": flat_candles(300), "BBB": flat_candles(50)}
    events = [
        event(APPLIED, ticker="AAA"),
        event(APPLIED, ticker="AAA"),
        event(APPLIED, ticker="BBB"),
        event(APPLIED, ticker="BBB"),
    ]

    text = render_markdown(assess_universe(candles, events, thresholds()), universe_sha="abc")

    assert "NOT A VERDICT" in text
    assert "universe sha256: `abc`" in text
    assert "(a) fewer than two events in history" in text
    assert "**BBB**" in text
    assert "| AAA |" in text


def test_universe_payload_bumps_version_and_records_reasons() -> None:
    candles = flat_candles(100)
    quality = assess_ticker("BBB", candles, [event(APPLIED)], thresholds())
    base = {"version": "1", "rule": "frozen rule", "tickers": ["AAA", "BBB"], "sha256": "old"}

    payload = universe_payload(
        base,
        ["AAA"],
        [quality],
        sha256="new",
        today=date(2026, 11, 16),
        thresholds=thresholds(),
    )

    assert payload["version"] == "2"
    assert payload["tickers"] == ["AAA"]
    assert payload["sha256"] == "new"
    assert payload["rule"] == "frozen rule"
    assert payload["created"] == "2026-11-16"
    assert payload["quality"]["excluded"][0]["ticker"] == "BBB"
    assert payload["quality"]["excluded"][0]["reasons"]


def test_thresholds_come_from_the_config_not_from_a_flag() -> None:
    loaded = load_quality_thresholds("config/validation.json")

    assert loaded.min_events == 2
    assert loaded.min_bars == 250
    assert loaded.min_applied_share == 0.6
    assert loaded.expected_gap_sigma_multiplier == 2.0
    assert loaded.large_move_percent == 20.0
    assert loaded.max_gap_days == 20
    assert loaded.version == "11"


def test_rule_b_judges_two_events_as_they_stand() -> None:
    """Option B (ADR-033 item 17): there is no four-event floor.

    A share of one of two is judged as it stands, because adding a floor now, after
    the report showed whom it would save, would be a rule introduced after the fact.
    """
    candles = flat_candles(300, step=1.0)
    sigma = daily_sigma_percent(candles)
    assert sigma is not None
    events = [
        event(APPLIED, expected=sigma * 4.0),
        event(NO_GAP_MATCH, expected=sigma * 5.0),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.eligible == 2
    assert quality.applied_share == 0.5
    assert any(reason.startswith("(b)") for reason in quality.reasons)


def test_rule_b_excludes_four_events_at_half() -> None:
    candles = flat_candles(300, step=1.0)
    sigma = daily_sigma_percent(candles)
    assert sigma is not None
    events = [
        event(APPLIED, expected=sigma * 4.0),
        event(APPLIED, expected=sigma * 4.0),
        event(NO_GAP_MATCH, expected=sigma * 4.0),
        event(NO_GAP_MATCH, expected=sigma * 4.0),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.eligible == 4
    assert quality.applied_share == 0.5
    assert any(reason.startswith("(b)") for reason in quality.reasons)


def test_rule_b_keeps_exactly_sixty_percent() -> None:
    """The boundary is strict: 0.6 is not below 0.6.

    Five events are needed for an exact 0.6 — four can only give 0.25, 0.5, 0.75
    or 1.0, so the case is written with five.
    """
    candles = flat_candles(300, step=1.0)
    sigma = daily_sigma_percent(candles)
    assert sigma is not None
    events = [
        event(APPLIED, expected=sigma * 4.0),
        event(APPLIED, expected=sigma * 4.0),
        event(APPLIED, expected=sigma * 4.0),
        event(NO_GAP_MATCH, expected=sigma * 4.0),
        event(NO_GAP_MATCH, expected=sigma * 4.0),
    ]

    quality = assess_ticker("AAA", candles, events, thresholds())

    assert quality.eligible == 5
    assert quality.applied_share == 0.6
    assert not quality.excluded
    assert any("between" in note for note in quality.notes)


def test_checkable_split_reports_three_groups() -> None:
    """The report shows how many tickers rule (b) could judge, for ADR-033 item 17."""
    candles = {ticker: flat_candles(300, step=1.0) for ticker in ("T4", "T2", "T0")}
    sigma = daily_sigma_percent(candles["T4"])
    assert sigma is not None
    events = (
        [event(APPLIED, ticker="T4", expected=sigma * 4.0) for _ in range(4)]
        + [event(APPLIED, ticker="T2", expected=sigma * 4.0) for _ in range(2)]
        + [event(NO_GAP_MATCH, ticker="T0", expected=sigma * 0.3) for _ in range(2)]
    )

    report = assess_universe(candles, events, thresholds())

    assert report.checkable_split() == {"at_least_4": 1, "one_to_three": 1, "none": 1}
    assert report.describe()["checkable"] == report.checkable_split()
    text = render_markdown(report)
    assert "1 ticker(s) with >= 4" in text
    assert "1 with 1-3" in text
    assert "1 with none" in text


def test_a_gap_inside_the_2022_halt_is_kept_in_data_and_not_listed() -> None:
    """The February-March 2022 halt is the market, not the ticker."""
    candles = [
        Candle(
            open_time=datetime(2021, 1, 1, tzinfo=UTC) + timedelta(days=index),
            open=100.0,
            high=100.1,
            low=99.9,
            close=100.0,
            volume=1000,
        )
        for index in range(500)
    ]
    halted = [
        candle
        for candle in candles
        if not datetime(2022, 2, 28, tzinfo=UTC)
        <= candle.open_time
        <= datetime(2022, 3, 23, tzinfo=UTC)
    ]

    quality = assess_ticker("AAA", halted, [event(APPLIED), event(APPLIED)], thresholds())
    report = assess_universe({"AAA": halted}, [event(APPLIED), event(APPLIED)], thresholds())
    text = render_markdown(report)

    assert quality.max_gap_days > 20
    assert quality.max_gap_outside_halt_days <= 20
    assert report.halt_only_gaps() == 1
    assert "only inside the February-March 2022" in text
    assert not any("series gap" in note for note in quality.notes)


def test_power_universe_v2_matches_its_sha256() -> None:
    """The frozen list is reproducible from the file itself (v1 hash is history)."""
    universe = load_power_universe("config/power_universe.json")

    assert universe.version == "2"
    assert len(universe.tickers) == 71
    assert universe.sha256 == universe_sha256(universe.tickers)
    assert universe.sha256.startswith("7b93ae89a345")
