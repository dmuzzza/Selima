"""Deadband MA: warmup, damping modes, break-through, causality, validation."""

import pytest

from src.visualization.adaptive_ma import deadband_ma, ema, sma

# ── baseline SMA ───────────────────────────────────────────────────────────


def test_sma_warms_up_with_none():
    assert sma([1.0, 2.0, 3.0, 4.0], 3) == [None, None, pytest.approx(2.0), pytest.approx(3.0)]


def test_sma_rejects_non_positive_period():
    with pytest.raises(ValueError, match="period must be positive"):
        sma([1.0, 2.0], 0)


def test_sma_propagates_missing_values():
    """A `None` inside the window makes the average missing, not zero."""
    assert sma([1.0, None, 3.0], 2) == [None, None, None]


# ── EMA ────────────────────────────────────────────────────────────────────


def test_ema_is_seeded_with_the_first_sma_window():
    assert ema([1.0, 2.0, 3.0, 4.0], 3) == [
        None,
        None,
        pytest.approx(2.0),
        pytest.approx(3.0),
    ]


def test_ema_applies_the_standard_smoothing_factor():
    """alpha = 2 / (period + 1); after the seed each bar moves 50% at period 3."""
    closes = [10.0, 10.0, 10.0, 20.0, 20.0]

    line = ema(closes, 3)

    assert line[2] == pytest.approx(10.0)
    assert line[3] == pytest.approx(15.0)
    assert line[4] == pytest.approx(17.5)


def test_ema_stays_flat_on_a_flat_series():
    line = ema([100.0] * 10, 5)

    assert line[:4] == [None] * 4
    assert all(value == pytest.approx(100.0) for value in line[4:])


def test_ema_shorter_than_the_period_is_all_none():
    assert ema([1.0, 2.0], 5) == [None, None]


def test_ema_rejects_non_positive_period():
    with pytest.raises(ValueError, match="period must be positive"):
        ema([1.0, 2.0], 0)


def test_ema_is_causal():
    """Appending a bar must not change any earlier value."""
    closes = [float(value) for value in range(1, 40)]

    full = ema(closes, 5)
    truncated = ema(closes[:-1], 5)

    assert full[:-1] == truncated


# ── deadband: damping ──────────────────────────────────────────────────────


def test_flat_series_stays_flat_in_both_modes():
    closes = [100.0] * 30

    for mode in ("pairwise", "cumulative"):
        line = deadband_ma(closes, 20, 1.0, mode=mode)
        assert line[:19] == [None] * 19
        assert all(value == pytest.approx(100.0) for value in line[19:])


def test_small_step_is_damped_by_the_pairwise_average():
    """Inside the deadband the new value is the mean of line and MA."""
    # MA3 on this ramp is exactly 100, 100.5, 101, ... so the step is known.
    closes = [99.5, 100.0, 100.5, 101.0, 101.5]
    line = deadband_ma(closes, 3, 1.0, mode="pairwise")

    # ma[2] = 100.0 -> first line value
    assert line[2] == pytest.approx(100.0)
    # ma[3] = 100.5, step 0.5% -> (100.0 + 100.5) / 2
    assert line[3] == pytest.approx(100.25)
    # ma[4] = 101.0, step from 100.25 is 0.75% -> (100.25 + 101.0) / 2
    assert line[4] == pytest.approx(100.625)


def test_cumulative_mode_averages_the_whole_calm_stretch():
    closes = [99.5, 100.0, 100.5, 101.0, 101.5]
    line = deadband_ma(closes, 3, 1.0, mode="cumulative")

    assert line[2] == pytest.approx(100.0)
    assert line[3] == pytest.approx((100.0 + 100.5) / 2)
    # third value joins the same stretch: mean of 100.0, 100.5, 101.0
    assert line[4] == pytest.approx((100.0 + 100.5 + 101.0) / 3)


def test_cumulative_lags_more_than_pairwise_on_a_steady_ramp():
    closes = [100.0 + index for index in range(40)]
    pairwise = deadband_ma(closes, 5, 5.0, mode="pairwise")
    cumulative = deadband_ma(closes, 5, 5.0, mode="cumulative")

    # Lower line = more lag; the running mean must sit below the two-point one.
    assert pairwise[-1] is not None
    assert cumulative[-1] is not None
    assert cumulative[-1] < pairwise[-1]


# ── deadband: breaks ───────────────────────────────────────────────────────


def test_large_step_passes_through_unchanged():
    """A move above the threshold resets the line to the raw MA."""
    closes = [100.0] * 20 + [110.0] * 3
    line = deadband_ma(closes, 3, 1.0, mode="pairwise")

    # After the jump the MA itself moves far above 1% and must not be damped.
    ma_after = sum(closes[-3:]) / 3
    assert line[-1] == pytest.approx(ma_after)


def test_cumulative_stretch_resets_after_a_break():
    closes = [100.0] * 20 + [120.0] + [120.0] * 5
    line = deadband_ma(closes, 3, 1.0, mode="cumulative")

    # After the break the running sum restarts from the current MA, so the last
    # value equals the raw average of the new level.
    assert line[-1] == pytest.approx(120.0)


# ── causality ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["pairwise", "cumulative"])
def test_values_do_not_depend_on_future_bars(mode):
    """Truncating the series must not change the values that remain."""
    closes = [100.0, 101.0, 102.0, 101.5, 103.0, 99.0, 104.0, 105.5, 102.0, 108.0]

    full = deadband_ma(closes, 3, 1.0, mode=mode)
    truncated = deadband_ma(closes[:7], 3, 1.0, mode=mode)

    assert full[:7] == truncated


def test_a_new_bar_never_rewrites_an_earlier_value():
    closes = [100.0 + (index % 3) for index in range(30)]
    before = deadband_ma(closes, 5, 1.0, mode="pairwise")
    after = deadband_ma([*closes, 100.0], 5, 1.0, mode="pairwise")

    assert after[:-1] == before


# ── validation ─────────────────────────────────────────────────────────────


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError, match="unknown mode"):
        deadband_ma([1.0, 2.0, 3.0], 2, 1.0, mode="median")


def test_non_positive_threshold_is_rejected():
    with pytest.raises(ValueError, match="threshold_pct must be positive"):
        deadband_ma([1.0, 2.0, 3.0], 2, 0.0)
