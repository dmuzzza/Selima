"""Doji candles among the body extrema (ADR-044).

A doji is a bar whose body is almost nonexistent: the open and the close are
nearly the same, so the shadow — not the body — carries the range. In a body
extrema list (ADR-042) such a bar is the strongest kind of turning point: the
price pushed away and came back to where it started.

The rule is one number: `body / (high - low) <= max_body_ratio`. Shadows are
irrelevant by construction — the ratio compares the body with the whole range,
so a long-legged doji and a small one both qualify.

Only bars that already are extrema are considered: the caller passes the list.
The module is pure: no database, no network, no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from src.market_data.models import Candle
from src.visualization.situation import MAJOR, BodyExtremum


@dataclass(frozen=True)
class Doji:
    """An extremum bar whose body is a small share of its range."""

    index: int
    time: datetime
    price: float
    kind: str
    body: float
    range: float
    scale: str = MAJOR

    @property
    def body_ratio(self) -> float:
        """Body as a share of the full range; 0.0 when the range is empty."""
        return self.body / self.range if self.range else 0.0

    @property
    def is_high(self) -> bool:
        return self.kind == "high"


def find_doji(
    candles: Sequence[Candle],
    extrema: Sequence[BodyExtremum],
    *,
    max_body_ratio: float = 0.1,
) -> list[Doji]:
    """Extrema that are doji, one entry per bar.

    A bar can be both a major and a minor extremum; the major entry wins, so
    the page never draws two triangles on the same candle. A bar with no range
    (a flat weekend bar) is skipped: there is nothing to be a share of.

    Raises:
        ValueError: `max_body_ratio` outside [0, 1].
    """
    if not 0 <= max_body_ratio <= 1:
        raise ValueError(f"max_body_ratio must be in [0, 1], got {max_body_ratio}")

    found: dict[int, Doji] = {}
    for extremum in extrema:
        candle = candles[extremum.index]
        span = candle.high - candle.low
        if span <= 0:
            continue
        body = abs(candle.close - candle.open)
        if body / span > max_body_ratio:
            continue
        existing = found.get(extremum.index)
        if existing is not None and (existing.scale == MAJOR or extremum.scale != MAJOR):
            continue
        found[extremum.index] = Doji(
            index=extremum.index,
            time=extremum.time,
            price=extremum.price,
            kind=extremum.kind,
            body=body,
            range=span,
            scale=extremum.scale,
        )
    return sorted(found.values(), key=lambda item: item.index)


def summarize(doji: Sequence[Doji]) -> dict[str, int]:
    """Counts for the page header."""
    return {
        "doji": len(doji),
        "doji_high": sum(1 for item in doji if item.is_high),
        "doji_low": sum(1 for item in doji if not item.is_high),
    }
