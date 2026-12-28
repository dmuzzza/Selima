"""Single trade simulation engine shared by all strategies.

The engine replays signals over candles and applies exit rules (TP/SL). It is
deliberately small: strategies provide signals and, optionally, an entry filter;
everything related to position sizing, exits and PnL is handled here once.

Levels come from an `ExitPolicy` (`src/backtest/exit_policy.py`, ADR-019): the
engine never knows whether they are percentages, ATR multiples or levels.

Known limitations, kept as-is to preserve historical backtest results and to be
addressed separately (T3-5):

- one position at a time (no pyramiding, no parallel positions);
- when a single candle touches both TP and SL, SL wins (pessimistic assumption:
  the intrabar order of events is unknown, so the worse outcome is reported);
- exit time is the close of the candle that triggered the exit (open time plus
  `bar_duration`), not the moment the level was actually touched;
- gaps are handled at the candle open only: if the candle opens beyond a level,
  the fill is the open price, not the level;
- intrabar slippage is not modelled; spread and slippage are a flat per-side
  cost applied to the fill price (`src/backtest/costs.py`, ADR-016), so a
  limit TP fills exactly at its level and a market exit pays half spread plus
  slippage;
- TP/SL levels are built from the **raw** candle open, not from the cost-adjusted
  fill. Costs therefore never change *which* trades happen or when they exit:
  the same signal set produces the same trade set with and without costs, only
  the rubles differ. This keeps a cost model auditable (ADR-017).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from src.backtest.costs import ZERO_COSTS, CostModel
from src.backtest.exit_policy import ExitPolicy
from src.backtest.exit_rules import BarExitRule, ExitFill
from src.market_data.models import Candle
from src.strategies.base_strategy import PartialExit, Signal, Trade

# entry_filter(candle_index, candle, signal) -> True to allow the entry
EntryFilter = Callable[[int, Candle, Signal], bool]
# entry_bars(candle) -> True if an entry may be filled on this bar
EntryBars = Callable[[Candle], bool]
# on_close(trade, balance_at_entry) -> None; fills pnl_abs/pnl_percent on the trade
CloseHandler = Callable[[Trade, float], None]


@dataclass(frozen=True)
class SizingRules:
    """Position size as a share of the current balance."""

    initial_balance: float = 100_000.0
    position_size_percent: float = 100.0

    def position_size(self, balance: float) -> float:
        """Money amount allocated to the next position."""
        return balance * (self.position_size_percent / 100.0)


class TradeSimulator:
    """Replay signals over candles and produce closed/open trades."""

    def __init__(
        self,
        *,
        exit_policy: ExitPolicy,
        sizing: SizingRules,
        on_close: CloseHandler,
        entry_filter: EntryFilter | None = None,
        entry_bars: EntryBars | None = None,
        allow_short: bool = True,
        bar_duration: timedelta | None = None,
        costs: CostModel | None = None,
        levels_from_fill: bool = False,
        exit_rule: BarExitRule | None = None,
        logger=None,
        debug: bool = False,
    ) -> None:
        self.exit_policy = exit_policy
        self.sizing = sizing
        self.on_close = on_close
        self.entry_filter = entry_filter
        # Bars where an entry may be filled. None keeps the rule "the bar right
        # after the signal"; a strategy may exclude bars (weekend sessions for
        # trends_levels), and a signal stays pending while only excluded bars
        # separate it from the entry bar.
        self.entry_bars = entry_bars
        self.allow_short = allow_short
        # Duration of one candle: exit_time is reported as the close of the bar
        # that triggered the exit. None keeps the raw candle open time.
        self.bar_duration = bar_duration
        # Spread and slippage applied to execution prices only, never to the
        # TP/SL levels themselves (ADR-016).
        self.costs: CostModel = costs if costs is not None else ZERO_COSTS
        # Sensitivity only: build TP/SL from the cost-adjusted fill, the way a
        # live account does after the order is executed. Off by default, because
        # it makes the trade set depend on the cost model (ADR-017).
        self.levels_from_fill = levels_from_fill
        # Exits decided bar by bar (time exit, close-based stop) instead of
        # touching TP/SL levels. None keeps the percentage path untouched.
        self.exit_rule = exit_rule
        self.logger = logger
        self.debug = debug

    def run(self, candles: list[Candle], signals: list[Signal]) -> list[Trade]:
        """Simulate trades for the given candles and signals."""
        trades: list[Trade] = []
        trade_id = 1
        current: Trade | None = None
        balance = self.sizing.initial_balance
        # Index of the bar where the previous trade closed; the rule may require
        # a pause before the next entry (ADR-038 п.5: one bar of waiting).
        last_exit_index: int | None = None
        wait_bars = self.exit_rule.wait_bars_after_exit if self.exit_rule is not None else 0

        for candle_idx, candle in enumerate(candles):
            if current is not None and self._try_rule_exit(current, candles, candle_idx, balance):
                balance += current.pnl_abs or 0.0
                trades.append(current)
                last_exit_index = candle_idx
                current = None
                continue

            # With a bar rule the rule owns every exit: the level stored on the
            # trade is informational, so the percentage path must not fire on it
            # (a gap through that level would close the trade one bar early).
            if (
                current is not None
                and self.exit_rule is None
                and self._try_exit(current, candle, candle_idx, balance)
            ):
                balance += current.pnl_abs or 0.0
                trades.append(current)
                last_exit_index = candle_idx
                current = None
                continue

            if current is None:
                if last_exit_index is not None and candle_idx <= last_exit_index + wait_bars:
                    continue
                current = self._try_entry(
                    candle_idx, candle, candles, signals, balance, trade_id
                )
                if current is not None:
                    trade_id += 1

        # Position still open at the end of the period
        if current is not None:
            # Not an exit: the trade is reported open, but the reason tells an
            # audit that the period, not TP/SL, ended it.
            current.exit_reason = "TIME"
            trades.append(current)

        return trades

    def _try_rule_exit(
        self, trade: Trade, candles: list[Candle], candle_idx: int, balance: float
    ) -> bool:
        """Close the trade (or a part of it) when the bar-level rule says so.

        Runs before `_try_exit`: a rule-based strategy has no meaningful TP/SL
        levels, and `_try_exit` would find nothing to touch anyway. A rule may
        return several fills on one bar (a split take), and the trade stays open
        until the last part is closed.
        """
        if self.exit_rule is None:
            return False
        fills = self.exit_rule.check(trade, candles, candle_idx, self.bar_duration)
        if not fills:
            return False

        for fill in fills:
            self._apply_fill(trade, fill, candle_idx, balance)
        if trade.closed_fraction < 1.0 - 1e-9:
            return False
        if self.debug and self.logger:
            self.logger.debug(f"→ {trade} | Balance: {balance + (trade.pnl_abs or 0.0):.2f}")
        return True

    def _apply_fill(
        self, trade: Trade, fill: ExitFill, candle_idx: int, balance: float
    ) -> None:
        """Record one exit fill: costs on the fill, raw price kept for auditing.

        A fill that closes the whole position (the default `fraction = 1.0`)
        takes the plain path: the trade gets its exit fields and PnL. A partial
        fill only appends a `PartialExit`; the exit fields are written when the
        last part closes, so `is_open()` stays true while a part is still on.
        """
        fill_price = self.costs.exit_price(fill.price, trade.is_long(), fill.exit_type)
        if fill.fraction >= 1.0 - 1e-9 and not trade.partials:
            trade.exit_time = fill.time
            trade.exit_index = candle_idx
            trade.raw_exit_price = fill.price
            trade.exit_price = fill_price
            trade.exit_type = fill.exit_type
            trade.exit_reason = fill.reason
            self.on_close(trade, balance)
            return

        trade.partials.append(
            PartialExit(
                index=candle_idx,
                time=fill.time,
                raw_price=fill.price,
                price=fill_price,
                exit_type=fill.exit_type,
                reason=fill.reason,
                fraction=fill.fraction,
            )
        )
        if trade.closed_fraction < 1.0 - 1e-9:
            return
        closed = sum(part.fraction for part in trade.partials)
        trade.exit_time = fill.time
        trade.exit_index = candle_idx
        trade.exit_type = fill.exit_type
        trade.exit_reason = fill.reason
        trade.raw_exit_price = sum(p.raw_price * p.fraction for p in trade.partials) / closed
        trade.exit_price = sum(p.price * p.fraction for p in trade.partials) / closed
        self.on_close(trade, balance)

    def _try_exit(self, trade: Trade, candle: Candle, candle_idx: int, balance: float) -> bool:
        """Close the trade if TP or SL was reached by this candle."""
        exit = self._detect_exit(trade, candle)
        if exit is None:
            return False

        exit_type, exit_reason, raw_price = exit
        # Costs are applied to the fill, not to the level: the level decides
        # *whether* the trade closes, the cost model decides at what price.
        fill_price = self.costs.exit_price(raw_price, trade.is_long(), exit_type)
        trade.exit_time = self._exit_time(candle)
        trade.exit_index = candle_idx
        trade.raw_exit_price = raw_price
        trade.exit_price = fill_price
        trade.exit_type = exit_type
        trade.exit_reason = exit_reason
        self.on_close(trade, balance)

        if self.debug and self.logger:
            self.logger.debug(f"→ {trade} | Balance: {balance + (trade.pnl_abs or 0.0):.2f}")
        return True

    def _exit_time(self, candle: Candle):
        """Exit timestamp: the close of the bar that triggered the exit.

        OHLC data does not tell when inside the bar the level was reached, so the
        end of the bar is used (conservative: hold time is never understated).
        """
        if self.bar_duration is None:
            return candle.open_time
        return candle.open_time + self.bar_duration

    def _detect_exit(self, trade: Trade, candle: Candle) -> tuple[str, str, float] | None:
        """Return (exit_type, exit_reason, exit_price) if the candle closed the trade.

        `exit_type` is `TP` or `SL` and decides the order type (limit vs market).
        `exit_reason` adds the *how*: `GAP` when the candle opened beyond the
        level, otherwise it repeats `exit_type`.

        Two cases are distinguished:

        1. Gap: the candle opened beyond a level. That level was never traded,
           so the fill is the open price (worse than the level for SL, better
           for TP). SL is checked first to stay pessimistic.
        2. Intrabar touch: the level was reached inside the candle. When both
           levels are reached, SL wins because the intrabar order is unknown.
        """
        is_long = trade.is_long()

        # 1. Gap at the candle open
        if is_long:
            if candle.open <= trade.sl_level:
                return "SL", "GAP", candle.open
            if candle.open >= trade.tp_level:
                return "TP", "GAP", candle.open
        else:
            if candle.open >= trade.sl_level:
                return "SL", "GAP", candle.open
            if candle.open <= trade.tp_level:
                return "TP", "GAP", candle.open

        # 2. Intrabar touch
        if is_long:
            hit_tp = candle.high >= trade.tp_level
            hit_sl = candle.low <= trade.sl_level
        else:
            hit_tp = candle.low <= trade.tp_level
            hit_sl = candle.high >= trade.sl_level

        if hit_sl:
            return "SL", "SL", trade.sl_level
        if hit_tp:
            return "TP", "TP", trade.tp_level
        return None

    def _entry_ready(
        self,
        signal: Signal,
        candle_idx: int,
        candle: Candle,
        candles: list[Candle],
    ) -> bool:
        """True when the signal may be filled on this bar.

        Without `entry_bars` the rule is the plain one: the bar right after the
        signal. With it, an entry is delayed while only excluded bars (e.g.
        weekend sessions) separate the signal from the first allowed bar; a
        signal whose next bar is excluded is not lost, it waits for the open of
        the next allowed bar.
        """
        if self.entry_bars is None:
            return signal.candle_index == candle_idx - 1
        if signal.candle_index >= candle_idx or not self.entry_bars(candle):
            return False
        if signal.candle_index == candle_idx - 1:
            return True
        return all(
            not self.entry_bars(candles[index])
            for index in range(signal.candle_index + 1, candle_idx)
        )

    def _try_entry(
        self,
        candle_idx: int,
        candle: Candle,
        candles: list[Candle],
        signals: list[Signal],
        balance: float,
        trade_id: int,
    ) -> Trade | None:
        """Open a trade on the candle that follows the signal candle."""
        for signal in signals:
            if not self._entry_ready(signal, candle_idx, candle, candles):
                continue
            if signal.signal_type == "BEARISH" and not self.allow_short:
                continue
            if self.entry_filter is not None and not self.entry_filter(candle_idx, candle, signal):
                continue

            is_long = signal.signal_type == "BULLISH"
            # Entry is a market order: half spread + slippage against the trader.
            entry_price = self.costs.entry_price(candle.open, is_long)
            position_size = self.sizing.position_size(balance)
            if self.exit_rule is not None:
                # The rule owns the levels: the stop is an ATR multiple computed
                # at signal time, the take profit does not exist.
                tp_level, sl_level = self.exit_rule.entry_levels(
                    candle.open, is_long, signal
                )
            else:
                # Levels come from the raw open, so the cost model cannot move them
                # and the trade set stays identical across cost scenarios (ADR-017).
                # `levels_from_fill` switches to the live convention for sensitivity.
                levels_base = entry_price if self.levels_from_fill else candle.open
                tp_level, sl_level = self.exit_policy.levels(levels_base, is_long=is_long)

            trade = Trade(
                trade_id=trade_id,
                entry_time=candle.open_time,
                entry_index=candle_idx,
                entry_price=entry_price,
                signal_type=signal.signal_type,
                tp_level=tp_level,
                sl_level=sl_level,
                quantity=position_size,
                raw_entry_price=candle.open,
            )

            # A split-take rule brings a plan: the take ladder built from the
            # raw open and the stops that follow each take, built from the real
            # fill price. It travels on the trade, never on the rule (ADR-058).
            planner = getattr(self.exit_rule, "entry_plan", None)
            if planner is not None:
                plan = planner(candle.open, entry_price, is_long, signal)
                trade.tp_levels = plan.tp_levels
                trade.stop_after = plan.stop_after

            if self.debug and self.logger:
                self.logger.debug(
                    f"ENTRY #{trade.trade_id}: {trade.signal_type} @ {entry_price:.2f} "
                    f"(SIZE: {position_size:.0f}₽)"
                )
            return trade

        return None
