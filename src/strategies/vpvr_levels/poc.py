"""Causal volume-by-price levels: POC, value area and the profile (ADR-069).

For every bar `t` the profile is built from the last `window` bars of the series
(`t - window + 1 .. t`), so the level is known on the close of `t` and may be
used from `t + 1` only: cutting the series cannot change `poc[t]` for any bar
that stays in it (prefix invariance, ADR-055).

Price is binned on an absolute grid: the step in rubles is derived once from the
first close of the series (`step_pct` percent, rounded to 1/2/5 × 10^n), and the
bin of a price is `floor(price / step)`. An absolute grid keeps a level at the
same price when the window slides; a grid rebuilt from the window's own range
would move it every bar.

A bar's volume is spread over the bins its `[low, high]` range touches, in
proportion to the overlap: OHLC gives no trades inside the bar, and the equal
spread is the standard reading. POC is the centre of the heaviest bin; the value
area is grown from it by the next heavier neighbour bin until `value_area_pct`
of the window volume is covered (VAH is the top of the highest included bin,
VAL the bottom of the lowest).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from src.market_data.models import Candle


@dataclass(frozen=True)
class CausalPoc:
    """POC and value area of one bar, built from the window that ends on it."""

    index: int
    poc: float
    vah: float
    val: float


def nice_step(value: float) -> float:
    """Round a price step to 1/2/5 × 10^n, so the grid reads like a price axis."""
    if value <= 0:
        raise ValueError(f"step must be positive, got {value}")
    magnitude = 10 ** math.floor(math.log10(value))
    norm = value / magnitude
    mult = 1.0 if norm <= 1.5 else 2.0 if norm <= 3.5 else 5.0 if norm <= 7.5 else 10.0
    return mult * magnitude


def step_for(price: float, step_pct: float) -> float:
    """The bin step in rubles: `step_pct` percent of `price`, rounded to a nice step."""
    if step_pct <= 0:
        raise ValueError(f"step_pct must be positive, got {step_pct}")
    if price <= 0:
        raise ValueError(f"reference price must be positive, got {price}")
    return nice_step(price * step_pct / 100.0)


def _bin_index(price: float, step: float) -> int:
    return math.floor(price / step)


def _bin_center(index: int, step: float) -> float:
    return (index + 0.5) * step


def distribute(candle: Candle, step: float) -> dict[int, float]:
    """Spread the bar volume over the bins its range touches (overlap share)."""
    if candle.volume <= 0:
        return {}
    low, high = candle.low, candle.high
    if high <= low:
        return {_bin_index(low, step): float(candle.volume)}
    span = high - low
    first = _bin_index(low, step)
    last = _bin_index(high, step)
    shares: dict[int, float] = {}
    for index in range(first, last + 1):
        left = max(low, index * step)
        right = min(high, (index + 1) * step)
        overlap = right - left
        if overlap > 0:
            shares[index] = float(candle.volume) * overlap / span
    return shares


def dense_profile(candles: Sequence[Candle], step: float) -> list[tuple[int, float]]:
    """Dense `(bin_index, volume)` profile: zero-volume bins inside the range stay."""
    if not candles:
        return []
    volumes: dict[int, float] = {}
    for candle in candles:
        for index, volume in distribute(candle, step).items():
            volumes[index] = volumes.get(index, 0.0) + volume
    if not volumes:
        return []
    first, last = min(volumes), max(volumes)
    return [(index, volumes.get(index, 0.0)) for index in range(first, last + 1)]


def _smooth(volumes: list[float], width: int) -> list[float]:
    """Moving average over `width` bins (odd, >= 1); 1 leaves the volumes as they are."""
    if width <= 1:
        return volumes
    half = width // 2
    result: list[float] = []
    for index in range(len(volumes)):
        left = max(0, index - half)
        right = min(len(volumes), index + half + 1)
        chunk = volumes[left:right]
        result.append(sum(chunk) / len(chunk))
    return result


def pick_poc(volumes: Sequence[float]) -> int:
    """Index of the heaviest bin; a tie goes to the lower bin (deterministic)."""
    best = 0
    for index, volume in enumerate(volumes):
        if volume > volumes[best]:
            best = index
    return best


def value_area(
    volumes: Sequence[float], poc_index: int, share: float
) -> tuple[int, int]:
    """Grow the value area from the POC bin by the heavier neighbour bin."""
    if not volumes:
        return 0, 0
    total = sum(volumes)
    if total <= 0:
        return poc_index, poc_index
    low = high = poc_index
    covered = volumes[poc_index]
    while covered < total * share and (low > 0 or high < len(volumes) - 1):
        up = volumes[high + 1] if high < len(volumes) - 1 else -1.0
        down = volumes[low - 1] if low > 0 else -1.0
        if up >= down:
            high += 1
            covered += volumes[high]
        else:
            low -= 1
            covered += volumes[low]
    return low, high


def causal_poc(
    candles: Sequence[Candle],
    *,
    window: int = 70,
    step_pct: float = 0.25,
    value_area_pct: float = 0.7,
    smooth_bins: int = 0,
) -> list[CausalPoc]:
    """POC and value area of every bar that has a full window behind it.

    The step is derived once from the first close of the series: the grid is
    absolute, so a level does not move when the window slides. The first
    `window - 1` bars have no full window and give no level.
    """
    if window < 1:
        raise ValueError(f"window must be >= 1, got {window}")
    if not candles:
        return []
    step = step_for(candles[0].close, step_pct)
    if smooth_bins < 0 or (smooth_bins > 0 and smooth_bins % 2 == 0):
        raise ValueError(f"smooth_bins must be 0 (off) or odd, got {smooth_bins}")
    result: list[CausalPoc] = []
    for index in range(window - 1, len(candles)):
        chunk = candles[index - window + 1 : index + 1]
        profile = dense_profile(chunk, step)
        if not profile:
            continue
        bins = [item[0] for item in profile]
        volumes = _smooth([item[1] for item in profile], smooth_bins)
        poc_i = pick_poc(volumes)
        low_i, high_i = value_area(volumes, poc_i, value_area_pct)
        result.append(
            CausalPoc(
                index=index,
                poc=round(_bin_center(bins[poc_i], step), 2),
                vah=round((bins[high_i] + 1) * step, 2),
                val=round(bins[low_i] * step, 2),
            )
        )
    return result


def project_senior_poc(
    junior: Sequence[Candle],
    senior: Sequence[Candle],
    *,
    junior_duration: timedelta,
    senior_duration: timedelta,
    window: int = 70,
    step_pct: float = 0.25,
    smooth_bins: int = 0,
) -> list[dict]:
    """Senior POC projected onto the junior bars, causally (ADR-069).

    The senior POC of a senior bar is published at its close
    (`open_time + senior_duration`). A junior bar sees the last senior POC that
    was already published at its own close (`open_time + junior_duration`);
    while the current senior bar is still open, the previous value holds.

    Returns change points `[{"i": junior_index, "p": price}]`: from `i` until the
    next entry the senior POC is `price`.
    """
    if not junior or not senior:
        return []
    levels = causal_poc(
        senior, window=window, step_pct=step_pct, smooth_bins=smooth_bins
    )
    if not levels:
        return []
    events = [
        (senior[item.index].open_time + senior_duration, item.poc) for item in levels
    ]
    events.sort(key=lambda pair: pair[0])
    changes: list[dict] = []
    cursor = 0
    current: float | None = None
    for index, candle in enumerate(junior):
        close_time = candle.open_time + junior_duration
        while cursor < len(events) and events[cursor][0] <= close_time:
            value = events[cursor][1]
            if current is None or value != current:
                current = value
            cursor += 1
        if current is not None and (not changes or changes[-1]["p"] != current):
            changes.append({"i": index, "p": current})
    return changes


def last_profile(
    candles: Sequence[Candle],
    *,
    window: int = 70,
    step_pct: float = 0.25,
    smooth_bins: int = 0,
) -> list[list[float]]:
    """The profile of the last `window` bars as `[[bin_center, volume], ...]`."""
    if window < 1:
        raise ValueError(f"window must be >= 1, got {window}")
    if not candles:
        return []
    step = step_for(candles[0].close, step_pct)
    profile = dense_profile(candles[-window:], step)
    if not profile:
        return []
    volumes = _smooth([item[1] for item in profile], smooth_bins)
    return [
        [round(_bin_center(item[0], step), 2), round(volume, 2)]
        for item, volume in zip(profile, volumes, strict=True)
    ]
