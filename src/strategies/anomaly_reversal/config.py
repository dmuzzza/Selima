"""H2a strategy configuration (ADR-038).

TP/SL do not live here: exits are defined by the `by_rule` block in
`config/tp_sl.json` (ADR-019), because a percentage pair cannot express a time
exit plus a close-based stop.
"""

DEFAULT_CONFIG = {
    # Portfolio
    "initial_balance": 100_000.0,
    "position_size_percent": 100.0,
    # Long only: a short would need paid borrowing and add a second hypothesis.
    "allow_short": False,
    # Strategy parameters, frozen before the count (ADR-038). The ladder
    # (2.5, 1.5) -> (2.0, 1.5) -> (2.0, 1.0) is chosen by `scripts/h2a_power.py`
    # on trade counts alone; a run must pass the chosen step explicitly.
    "atr_period": 20,
    "atr_multiple": 2.5,
    "volume_multiple": 1.5,
    "volume_period": 20,
    "hold_bars": 3,
    "sl_atr_multiple": 2.0,
    # Ex-dividend dates (ISO, MSK) for this ticker. Filled by the caller: the
    # strategy must not read files (ADR-028). Absent means no exclusion.
    "ex_dates": [],
}


def get_default_config() -> dict:
    """Return a copy of the default configuration."""
    return DEFAULT_CONFIG.copy()


def get_config(timeframe: str, custom_config: dict | None = None) -> dict:
    """Build the configuration for a concrete timeframe."""
    config = get_default_config()
    if custom_config:
        config.update(custom_config)
    return config
