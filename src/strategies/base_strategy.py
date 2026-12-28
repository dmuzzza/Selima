"""
Base Strategy Class V1

Базовый класс для всех торговых стратегий.
Определяет единый интерфейс и общую логику.

═══════════════════════════════════════════════════════════════════════════
АРХИТЕКТУРА:
═══════════════════════════════════════════════════════════════════════════

Все стратегии наследуются от BaseStrategy и реализуют:
1. detect_signals() - определение сигналов
2. execute_trades() - симуляция торговли (общая реализация, переопределять не нужно)
3. code / name / description - атрибуты класса (нужны реестру и UI)

Общие методы (уже реализованы):
- calculate_stats() - расчёт статистики
- run() - запуск полного цикла
- _calculate_pnl() - расчёт PnL

═══════════════════════════════════════════════════════════════════════════
"""

import logging
import math
import statistics
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import ClassVar, Dict, List, Optional

from config.commissions import (
    calculate_margin_fee,
    calculate_trade_commissions,
    margin_nights,
)
from src.backtest.exit_policy import resolve_exit_policy
from src.market_data.models import Candle
from src.market_data.preparation import prepare_candles

logger = logging.getLogger(__name__)

# Below these counts a ratio is noise rather than a measurement: two or three
# trades give a "Sharpe" with no meaning, so the field stays None with a reason.
MIN_TRADES_FOR_SHARPE = 10
MIN_TRADES_FOR_ZSCORE = 30


# ═══════════════════════════════════════════════════════════════════════════
# 📊 УНИВЕРСАЛЬНЫЕ DATA STRUCTURES
# ═══════════════════════════════════════════════════════════════════════════


@dataclass
class Signal:
    """Универсальный торговый сигнал"""
    
    timestamp: datetime
    candle_index: int
    signal_type: str  # "BULLISH" | "BEARISH"
    price: float
    metadata: Dict = None  # Дополнительная информация (индикаторы, уровни и т.д.)

    def __repr__(self):
        return f"Signal({self.signal_type} @ idx={self.candle_index}, price={self.price:.2f})"


@dataclass(frozen=True)
class PartialExit:
    """One closed part of a position: price, order type, reason, share (ADR-058)."""

    index: int
    time: datetime
    raw_price: float
    price: float
    exit_type: str  # "TP" | "SL" | "TIME"
    reason: str  # "TP" | "GAP" | "SL" | "TIME"
    fraction: float  # доля первоначальной позиции


@dataclass
class Trade:
    """Универсальная торговая сделка"""
    
    trade_id: int
    entry_time: datetime
    entry_index: int
    entry_price: float
    signal_type: str  # "BULLISH" -> LONG, "BEARISH" -> SHORT

    tp_level: float
    sl_level: float
    quantity: float

    # Выход
    exit_time: Optional[datetime] = None
    exit_index: Optional[int] = None
    exit_price: Optional[float] = None
    exit_type: Optional[str] = None  # "TP" | "SL" (order type: limit | market)
    exit_reason: str | None = None  # "TP" | "SL" | "GAP" | "TIME"

    # Сырые цены без издержек рынка: нужны, чтобы отделить PnL цены
    # от спреда/проскальзывания (ADR-017)
    raw_entry_price: float | None = None
    raw_exit_price: float | None = None

    # Безубыток
    breakeven_triggered: bool = False

    pnl_percent: Optional[float] = None
    pnl_abs: Optional[float] = None

     # ✅ НОВЫЕ ПОЛЯ ДЛЯ MFE/MAE
    mfe_percent: Optional[float] = None  # Maximum Favorable Excursion (макс. потенциальная прибыль)
    mae_percent: Optional[float] = None  # Maximum Adverse Excursion (макс. потенциальный убыток)

    # Движение цены после входа за 25 свечей
    post_entry_up_move: Optional[float] = None
    post_entry_down_move: Optional[float] = None

    # ✅ КОМИССИИ (для отладки и метрик)
    commission_open: float = 0.0      # Комиссия за открытие
    commission_close: float = 0.0     # Комиссия за закрытие
    commission_margin: float = 0.0    # Маржинальная комиссия (за дни)
    commission_total: float = 0.0     # Итого комиссий
    
    # PnL до и после комиссий
    pnl_gross: Optional[float] = None   # PnL по ценам исполнения, до комиссий
    pnl_net: Optional[float] = None     # PnL после комиссий
    # Три слоя PnL (ADR-017): цена -> издержки рынка -> комиссия
    pnl_price: float | None = None              # по сырым ценам, без издержек
    pnl_after_market_costs: float | None = None  # после спреда/проскальзывания
    market_cost: float | None = None             # pnl_after_market_costs - pnl_price

    # Название паттерна (для candle_patterns и др. стратегий)
    pattern_name: Optional[str] = None

    # Частичные выходы (ADR-058): лестница тейков и стопы после них, плюс
    # уже закрытые части. Пустой `partials` — сделка закрыта одним выходом.
    tp_levels: tuple[float, ...] = ()
    stop_after: tuple[float, ...] = ()
    partials: list["PartialExit"] = field(default_factory=list)

    @property
    def closed_fraction(self) -> float:
        """Какая доля первоначальной позиции уже закрыта."""
        if not self.partials:
            return 1.0 if self.exit_price is not None else 0.0
        return sum(part.fraction for part in self.partials)

    def is_open(self) -> bool:
        """Открыта ли сделка?"""
        return self.exit_price is None

    def is_long(self) -> bool:
        """Это LONG позиция?"""
        return self.signal_type == "BULLISH"

    def is_short(self) -> bool:
        """Это SHORT позиция?"""
        return self.signal_type == "BEARISH"

    def __repr__(self):
        status = "OPEN" if self.is_open() else f"CLOSED ({self.exit_type})"
        direction = "LONG" if self.is_long() else "SHORT"
        pnl_str = f"{self.pnl_percent:+.2f}%" if self.pnl_percent else "N/A"
        return (
            f"Trade#{self.trade_id} {direction} {status} | "
            f"Entry: {self.entry_price:.2f} | Exit: {self.exit_price or 'N/A'} | "
            f"PnL: {pnl_str}"
        )


@dataclass
class StrategyStats:
    """Универсальная статистика стратегии

    Две доходности считаются от разных баз — это разные числа, а не дубли:

    - `total_pnl_percent` — PnL к **начальному капиталу счёта**
      (`initial_balance`). Отвечает на вопрос «сколько заработал счёт».
    - `total_pnl_percent_engaged` — PnL к **первоначально задействованному
      капиталу** (`initial_balance * position_size_percent / 100`). Отвечает на
      вопрос «сколько заработал капитал, который реально работал».

    При `position_size_percent = 100` обе совпадают; при меньшем значении
    вторая больше в `100 / position_size_percent` раз. База второй метрики —
    первоначальная, без компаундинга: фактический размер позиции растёт вместе
    с балансом (`SizingRules.position_size`), поэтому при прибыльной серии
    `total_pnl_percent_engaged` — верхняя оценка доходности задействованного
    капитала, а не точное значение.
    """

    total_trades: int = 0
    closed_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate: float = 0.0

    avg_win: float = 0.0
    avg_loss: float = 0.0
    avg_win_abs: float = 0.0   
    avg_loss_abs: float = 0.0 

    avg_hold_days: float = 0.0   # среднее дней удержания

    total_pnl: float = 0.0
    total_pnl_percent: float = 0.0
    # PnL к первоначально задействованному капиталу, не к initial_balance.
    total_pnl_percent_engaged: float = 0.0
    final_balance: float = 0.0

    # Целесообразность стратегии
    expectancy: float = 0.0
    profit_factor: float = 0.0
    payoff_ratio: float = 0.0
    max_drawdown: float = 0.0
    sharpe_ratio: Optional[float] = None
    # Why sharpe_ratio is None: not enough trades, zero dispersion, bad window.
    sharpe_ratio_reason: str | None = None
    z_score: Optional[float] = None
    # Why z_score is None: not enough trades, single-sign series, degenerate denominator.
    z_score_reason: str | None = None

    # Среднее движение цены после входа (за 25 свечей)
    median_long_up_move: float = 0.0
    median_short_down_move: float = 0.0

    def __repr__(self):
        return (
            f"StrategyStats:\n"
            f"  Total trades: {self.total_trades}\n"
            f"  Closed trades: {self.closed_trades}\n"
            f"  Winning: {self.winning_trades} | Losing: {self.losing_trades}\n"
            f"  Win rate: {self.win_rate:.2f}%\n"
            f"  Avg win: {self.avg_win:.2f}% | Avg loss: {self.avg_loss:.2f}%\n"
            f"  Total PnL: {self.total_pnl:.2f}₽ ({self.total_pnl_percent:+.2f}% of account / {self.total_pnl_percent_engaged:+.2f}% of engaged capital)\n"
            f"  Final balance: {self.final_balance:.2f}₽"
            f"  Avg hold: {self.avg_hold_days:.1f} days\n"
            f"  Median long up move: {self.median_long_up_move:.2f}%\n"
            f"  Median short down move: {self.median_short_down_move:.2f}%\n"
        )


# ═══════════════════════════════════════════════════════════════════════════
# 🏗️ БАЗОВЫЙ КЛАСС СТРАТЕГИИ
# ═══════════════════════════════════════════════════════════════════════════


class BaseStrategy(ABC):
    """
    Базовый класс для всех торговых стратегий.

    Каждая стратегия обязана реализовать `detect_signals()` и задать атрибуты
    класса `code`, `name`, `description`:

    - `code` — уникальный идентификатор в реестре (`sma_crossover`);
    - `name` — имя для UI;
    - `description` — краткое описание.

    Это атрибуты класса, а не свойства: реестр читает их без создания экземпляра
    (раньше `get_available_strategies()` конструировал стратегию только чтобы
    прочитать имя).
    """

    code: ClassVar[str] = ""
    name: ClassVar[str] = ""
    description: ClassVar[str] = ""

    def __init__(self, timeframe: str, config: Dict = None, debug: bool = False):
        """
        Инициализация базовой стратегии.
        
        Args:
            timeframe: Таймфрейм (e.g., "1h", "4h", "1d")
            config: Конфигурация стратегии (опционально)
            debug: Режим отладки
        """
        self.timeframe = timeframe
        self.config = config or {}
        self.debug = debug
        self.logger = logging.getLogger(self.__class__.__name__)

        # Данные стратегии
        self.signals: List[Signal] = []
        self.trades: List[Trade] = []
        self.stats: Optional[StrategyStats] = None

        # Параметры из конфига
        self.initial_balance = self.config.get("initial_balance", 100000.0)
        self.position_size_percent = self.config.get("position_size_percent", 100.0)

        # ✅ Режим торговли: allow_short=False → только LONG
        self.allow_short = self.config.get("allow_short", True)

        # TP/SL: explicit values in config win (walk-forward grid); otherwise the
        # policy is read from config/tp_sl.json. A missing key is an error, never
        # a silent fallback (T3-4, ADR-019).
        self.exit_policy = resolve_exit_policy(
            strategy_code=self.code or type(self).__name__,
            timeframe=timeframe,
            ticker=self.config.get("ticker"),
            config=self.config,
        )
        self.tp_percent = self.exit_policy.tp_percent
        self.sl_percent = self.exit_policy.sl_percent

        if self.debug:
            self.logger.debug(f"{self.name} initialized for {timeframe}")

    # ═══════════════════════════════════════════════════════════════════════
    # АБСТРАКТНЫЕ МЕТОДЫ (должны быть реализованы в подклассах)
    # ═══════════════════════════════════════════════════════════════════════

    @abstractmethod
    def detect_signals(self, candles: List[Candle]) -> List[Signal]:
        """
        Определить торговые сигналы на основе свечей.
        
        Args:
            candles: Список свечей
        
        Returns:
            List[Signal]: Список сигналов
        """
        pass

    def exit_policy_description(self) -> dict:
        """JSON-ready TP/SL description for reports (fingerprint included)."""
        return self.exit_policy.describe()

    @property
    def min_candles(self) -> int:
        """Bars needed before the first signal can be evaluated (warmup).

        The base class only requires a previous bar to compare against.
        Strategies with indicators override this with their own warmup: the value
        is passed to `prepare_candles()`, so the backtest and live reject short
        series at the same point instead of each keeping its own threshold
        (T3-8b, ADR-028).
        """
        return 2

    def entry_filter(self, candle_index: int, candle: Candle, signal: Signal) -> bool:
        """
        Разрешить или запретить вход по сигналу (хук для подклассов).

        Вызывается симулятором на свече входа, то есть на свече после сигнальной:
        здесь доступны цена открытия этой свечи и значения индикаторов с индексом
        `candle_index`.

        Args:
            candle_index: Индекс свечи, на которой открывается позиция
            candle: Сама свеча (цена входа — `candle.open`)
            signal: Сигнал, породивший попытку входа

        Returns:
            bool: True — вход разрешён, False — сигнал пропускается
        """
        return True

    def entry_bar(self, candle: Candle) -> bool:
        """Бар, на котором допускается исполнение входа (хук для подклассов).

        По умолчанию вход разрешён на любом баре: сигнал исполняется на
        следующей свече. Стратегия, у которой часть баров не входит в модель
        (например, выходные у `trends_levels`), возвращает здесь False, и
        сигнал ждёт открытия первого разрешённого бара — в бэктесте и в live
        одинаково (симулятор и аудит причинности читают этот же хук).
        """
        return True

    def execute_trades(self, candles: List[Candle]) -> List[Trade]:
        """
        Симулировать торговлю на основе сигналов (общий движок для всех стратегий).

        Единственная реализация цикла TP/SL — `src/backtest/simulator.py`.
        Стратегия не должна переопределять этот метод: различия в критериях входа
        задаются через `detect_signals()` и `entry_filter()`, а TP/SL — через
        `tp_percent`/`sl_percent` в конфиге.

        Args:
            candles: Список свечей

        Returns:
            List[Trade]: Список сделок (закрытые + открытая на конец периода)
        """
        # Импорт внутри метода: simulator импортирует модели из этого модуля.
        from src.backtest.simulator import SizingRules, TradeSimulator

        if not self.signals:
            self.logger.warning("No signals to execute.")
            self.trades = []
            return []

        simulator = TradeSimulator(
            exit_policy=self.exit_policy,
            sizing=SizingRules(
                initial_balance=self.initial_balance,
                position_size_percent=self.position_size_percent,
            ),
            on_close=self._calculate_pnl,
            entry_filter=self.entry_filter,
            # A strategy that declares excluded bars gets a delayed entry over
            # them; the default hook (every bar allowed) keeps the plain rule.
            entry_bars=(
                None
                if type(self).entry_bar is BaseStrategy.entry_bar
                else self.entry_bar
            ),
            allow_short=self.allow_short,
            bar_duration=self._bar_duration(),
            # Sensitivity only: TP/SL from the paid price instead of the raw open.
            levels_from_fill=self.config.get("levels_from_fill", False),
            # Bar-level exits (time exit, close-based stop) when the policy
            # defines them; None keeps the percentage TP/SL path (ADR-038).
            exit_rule=self.exit_policy.exit_rule,
            # Cost model is injected by the caller (scripts, walk-forward):
            # strategies must not read files or guess spreads (ADR-016).
            costs=self.config.get("costs"),
            logger=self.logger,
            debug=self.debug,
        )

        trades = simulator.run(candles, self.signals)
        self.trades = trades

        closed = len([t for t in trades if not t.is_open()])
        self.logger.info(f"Executed {len(trades)} trades ({closed} closed)")
        return trades

    def _bar_duration(self) -> Optional[timedelta]:
        """
        Длительность одной свечи таймфрейма стратегии.

        Нужна симулятору, чтобы записать `exit_time` как конец бара, в котором
        сработал TP/SL (внутрибарное время из OHLC неизвестно). Для неизвестного
        таймфрейма возвращается None — симулятор оставит время открытия свечи.
        """
        from src.market_data.timeframe import Timeframe

        try:
            return Timeframe(self.timeframe).to_timedelta
        except ValueError:
            self.logger.warning(
                f"Unknown timeframe '{self.timeframe}': exit_time stays at candle open"
            )
            return None

    # ═══════════════════════════════════════════════════════════════════════
    # ОБЩИЕ МЕТОДЫ (реализованы для всех стратегий)
    # ═══════════════════════════════════════════════════════════════════════

    def check_last_signal(self, candles: List[Candle]) -> Optional[Signal]:
        """
        Проверить, есть ли сигнал на ПОСЛЕДНЕЙ свече (для live-торговли).

        Дефолтная реализация: прогоняет detect_signals() по всей истории и берёт
        сигнал с индексом последней свечи. Стратегия не должна дублировать этот
        метод — иначе критерий входа в бэктесте и в live расходится.

        Args:
            candles: Список свечей

        Returns:
            Signal если сигнал на последней свече, иначе None

        Note:
            Вход готовится общей функцией `prepare_candles()`: тот же набор свечей,
            что видит бэктест (T3-8b, ADR-028). Фильтры входа, которые зависят от
            цены открытия СЛЕДУЮЩЕЙ свечи, здесь невозможны — такой фильтр разошёлся
            бы с бэктестом, поэтому он и не используется.
        """
        if not candles:
            self.logger.warning("No candles for last signal check")
            return None

        candles = prepare_candles(candles, min_bars=self.min_candles)
        if not candles:
            self.logger.warning("Insufficient candles for last signal check")
            return None

        signals = self.detect_signals(candles)
        last_index = len(candles) - 1

        for signal in reversed(signals):
            if signal.candle_index != last_index:
                continue
            # Тот же фильтр, что и в симуляции: при allow_short=False бэктест
            # не открывает SHORT, значит и live не должен.
            if signal.signal_type == "BEARISH" and not self.allow_short:
                self.logger.info("BEARISH signal ignored (allow_short=False)")
                return None
            return signal

        return None

    def execute_live_trades(
        self,
        orchestrator,
        ticker: str,
        figi: str
    ) -> List:
        """
        Выполнить реальную торговлю на основе сигналов из self.signals.

        Дефолтная реализация: передаёт сигналы в TradingOrchestrator с TP/SL
        стратегии. Стратегия не должна дублировать этот метод.

        Args:
            orchestrator: TradingOrchestrator для исполнения сделок
            ticker: Тикер инструмента (e.g., "SBER")
            figi: FIGI код инструмента

        Returns:
            List[LiveTrade]: Список созданных реальных сделок
        """
        if not self.signals:
            self.logger.warning("No signals to execute live.")
            return []

        signals = self.signals
        if not self.allow_short:
            # Тот же фильтр, что и в бэктесте: SHORT не открывается вовсе.
            signals = [s for s in signals if s.signal_type != "BEARISH"]
            if not signals:
                self.logger.info("No executable signals after allow_short filter")
                return []

        self.logger.info(
            f"🚀 Executing LIVE trades: {len(signals)} signals for {ticker}"
        )

        live_trades = orchestrator.process_signals(
            signals=signals,
            ticker=ticker,
            figi=figi,
            tp_percent=self.tp_percent,
            sl_percent=self.sl_percent
        )

        self.logger.info(
            f"✅ Live trading completed: {len(live_trades)} trades executed"
        )

        return live_trades

    def calculate_stats(self) -> StrategyStats:
        """
        Рассчитать статистику стратегии (универсальная реализация).
        
        Returns:
            StrategyStats: Статистика торговли
        """
        if not self.trades:
            self.logger.warning("No trades to calculate stats.")
            return StrategyStats()

        closed_trades = [t for t in self.trades if not t.is_open()]
        hold_days = [
            max(1, (t.exit_time - t.entry_time).days)   # min 1 день, как в _calculate_commissions
            for t in closed_trades
            if t.exit_time and t.entry_time
        ]
        avg_hold_days = sum(hold_days) / len(hold_days) if hold_days else 0.0
        winning_trades = [t for t in closed_trades if t.pnl_percent and t.pnl_percent > 0]
        losing_trades = [t for t in closed_trades if t.pnl_percent and t.pnl_percent <= 0]

        total_pnl = sum(t.pnl_abs for t in closed_trades if t.pnl_abs)
        total_pnl_percent = (total_pnl / self.initial_balance) * 100
        # Two different bases, see StrategyStats: account capital vs the capital
        # that actually worked. At position_size_percent = 100 they are equal.
        engaged_capital = self.initial_balance * (self.position_size_percent / 100.0)
        total_pnl_percent_engaged = (
            (total_pnl / engaged_capital) * 100 if engaged_capital > 0 else 0.0
        )

        win_rate = (
            (len(winning_trades) / len(closed_trades) * 100)
            if closed_trades
            else 0.0
        )

        avg_win = (
            sum(t.pnl_percent for t in winning_trades if t.pnl_percent)
            / len(winning_trades)
            if winning_trades
            else 0.0
        )

        avg_loss = (
            sum(t.pnl_percent for t in losing_trades if t.pnl_percent)
            / len(losing_trades)
            if losing_trades
            else 0.0
        )
        #  Avg Win/Avg Loss в рублях
        avg_win_abs = (
            sum(t.pnl_abs for t in winning_trades if t.pnl_abs)
            / len(winning_trades)
            if winning_trades
            else 0.0
        )

        avg_loss_abs = (
            sum(t.pnl_abs for t in losing_trades if t.pnl_abs)
            / len(losing_trades)
            if losing_trades
            else 0.0
        )

        final_balance = self.initial_balance + total_pnl

        # ═══════════════════════════════════════════════════════════════════════
        # 📊 РАСЧЁТ МЕТРИК ЦЕЛЕСООБРАЗНОСТИ СТРАТЕГИИ
        # ═══════════════════════════════════════════════════════════════════════
        
        # Expectancy = (Win_Rate × Avg_Win) - ((1 - Win_Rate) × |Avg_Loss|)
        # Win_Rate в долях (0.0 - 1.0), Avg_Win и Avg_Loss в процентах
        win_rate_decimal = win_rate / 100.0
        expectancy = (win_rate_decimal * avg_win) - ((1 - win_rate_decimal) * abs(avg_loss))
        
        # Profit Factor = Gross Profit / |Gross Loss|
        gross_profit = sum(t.pnl_net for t in winning_trades if t.pnl_net)
        gross_loss = abs(sum(t.pnl_net for t in losing_trades if t.pnl_net))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else 0.0
        
        # Payoff Ratio = Avg_Win / |Avg_Loss|
        payoff_ratio = avg_win / abs(avg_loss) if avg_loss != 0 else 0.0
        
        # Max Drawdown (пиковое падение баланса)
        # Рассчитываем кумулятивный PnL по сделкам и находим максимальную просадку
        cumulative_pnl = 0.0
        peak_balance = self.initial_balance
        max_drawdown = 0.0
        
        # Сортируем сделки по времени входа для корректного расчёта просадки
        sorted_trades = sorted(closed_trades, key=lambda t: t.entry_time)
        
        for trade in sorted_trades:
            if trade.pnl_net:
                cumulative_pnl += trade.pnl_net
                current_balance = self.initial_balance + cumulative_pnl
                
                if current_balance > peak_balance:
                    peak_balance = current_balance
                
                drawdown = peak_balance - current_balance
                drawdown_percent = (drawdown / peak_balance) * 100 if peak_balance > 0 else 0.0
                
                if drawdown_percent > max_drawdown:
                    max_drawdown = drawdown_percent
        

        # Sharpe Ratio (annualized, per trade)
        # mean(pnl_percent) / stdev(pnl_percent) * sqrt(trades_in_year)
        #
        # Trades are put in PnL-realization order: a result belongs to the moment
        # it is realized, so exit_time leads and entry_time breaks ties. The runs
        # test below is order-sensitive, and Sharpe must not depend on how the
        # trade list happened to be built.
        ordered_trades = sorted(
            closed_trades,
            key=lambda t: (t.exit_time or t.entry_time, t.entry_time),
        )
        returns = [t.pnl_percent for t in ordered_trades if t.pnl_percent is not None]
        sharpe_ratio = None
        sharpe_ratio_reason = None
        if len(returns) < MIN_TRADES_FOR_SHARPE:
            sharpe_ratio_reason = (
                f"{len(returns)} closed trades, minimum {MIN_TRADES_FOR_SHARPE}"
            )
        else:
            mean_ret = statistics.mean(returns)
            std_ret = statistics.stdev(returns)
            if std_ret <= 0:
                sharpe_ratio_reason = "zero dispersion of trade returns"
            else:
                # Window: earliest entry to latest exit across all trades. Taking
                # the exit of the last-opened trade underestimates the window
                # (that trade can close before others) and inflates the annual
                # multiplier.
                first_time = min(t.entry_time for t in ordered_trades)
                last_time = max(t.exit_time or t.entry_time for t in ordered_trades)
                years = (last_time - first_time).days / 365.0
                if years <= 0:
                    sharpe_ratio_reason = "non-positive time window"
                else:
                    trades_per_year = len(returns) / years
                    sharpe_ratio = (mean_ret / std_ret) * math.sqrt(trades_per_year)

        # Z-Score (серийность сделок / Wald-Wolfowitz runs test)
        # Бинарный список: 1 = win, 0 = loss
        binary = [1 if t.pnl_percent and t.pnl_percent > 0 else 0 for t in ordered_trades]
        N = len(binary)
        W = sum(binary)
        L = N - W
        z_score = None
        z_score_reason = None
        if N < MIN_TRADES_FOR_ZSCORE:
            z_score_reason = f"{N} closed trades, minimum {MIN_TRADES_FOR_ZSCORE}"
        elif W == 0 or L == 0:
            z_score_reason = "all trades have the same sign"
        else:
            # Считаем число серий R
            R = 1
            for i in range(1, N):
                if binary[i] != binary[i - 1]:
                    R += 1
            X = 2 * W * L
            numerator = N * (R - 0.5) - X
            denominator = (X * (X - 1) / (N - 1)) ** 0.5
            if denominator > 0:
                z_score = numerator / denominator
            else:
                z_score_reason = "degenerate denominator"

        # Медианное движение цены после входа (25 свечей)
        long_up_moves = [t.post_entry_up_move for t in closed_trades
                         if t.is_long() and t.post_entry_up_move is not None]
        short_down_moves = [t.post_entry_down_move for t in closed_trades
                            if t.is_short() and t.post_entry_down_move is not None]
        
        median_long_up = statistics.median(long_up_moves) if long_up_moves else 0.0
        median_short_down = statistics.median(short_down_moves) if short_down_moves else 0.0

        stats = StrategyStats(
            total_trades=len(self.trades),
            closed_trades=len(closed_trades),
            winning_trades=len(winning_trades),
            losing_trades=len(losing_trades),
            win_rate=win_rate,
            avg_win=avg_win,
            avg_loss=avg_loss,
            avg_win_abs=avg_win_abs,
            avg_loss_abs=avg_loss_abs,
            avg_hold_days=avg_hold_days,

            total_pnl=total_pnl,
            total_pnl_percent=total_pnl_percent,
            total_pnl_percent_engaged=total_pnl_percent_engaged,
            final_balance=final_balance,
            # ✅ Метрики целесообразности
            expectancy=expectancy,
            profit_factor=profit_factor,
            payoff_ratio=payoff_ratio,
            max_drawdown=max_drawdown,
            sharpe_ratio=sharpe_ratio,
            sharpe_ratio_reason=sharpe_ratio_reason,
            z_score=z_score,
            z_score_reason=z_score_reason,
            median_long_up_move=median_long_up,
            median_short_down_move=median_short_down,
        )

        self.stats = stats
        self.logger.info(f"\n{stats}")
        return stats

    def _calculate_commissions(self, trade: Trade, own_funds: float | None = None) -> None:
        """
        Рассчитать все комиссии для сделки.

        Транзакционная комиссия: 0.05% за открытие + 0.05% за закрытие
        Маржинальная комиссия: только за перенос ЗАНЯТОЙ у брокера суммы
        (для лонга — позиция минус собственные средства, для шорта — вся
        стоимость заёма), по тарифной таблице за каждый календарный день
        (ADR-018).

        Режим применения регулируется через config/commissions.py → COMMISSION_MODE:
            "ALL"        — на все сделки
            "LONG_ONLY"  — только LONG
            "SHORT_ONLY" — только SHORT
            "NONE"       — отключены

        Args:
            trade: Торговая сделка
            own_funds: Собственные средства на момент входа (баланс). Если не
                передан, считается, что позиция полностью покрыта, и плата за
                перенос не начисляется.
        """
        fees = calculate_trade_commissions(
            quantity=trade.quantity,
            entry_price=trade.entry_price,
            exit_price=trade.exit_price,
            entry_time=trade.entry_time,
            exit_time=trade.exit_time,
            is_long=trade.is_long(),
            own_funds=own_funds if own_funds is not None else trade.quantity,
            # Config override for informational runs (e.g. charging the commission
            # on both sides); None keeps the module-level COMMISSION_MODE.
            mode=self.config.get("commission_mode"),
        )
        trade.commission_open = fees.open
        trade.commission_close = fees.close
        trade.commission_margin = fees.margin
        trade.commission_total = fees.total


    def _calculate_pnl(self, trade: Trade, current_balance: float) -> None:
        """
        Рассчитать PnL для закрытой позиции (универсальный метод).

        Три слоя (ADR-017), чтобы отчёт нельзя было смешать:
            pnl_price              — по сырым ценам, без издержек и комиссий;
            pnl_after_market_costs — по ценам исполнения (спред + проскальзывание);
            pnl_net                — минус транзакционная и маржинальная комиссия.

        Args:
            trade: Торговая сделка
            current_balance: Баланс на момент входа (размер позиции)
        """
        if trade.exit_price is None:
            return

        if trade.partials:
            self._calculate_split_pnl(trade, current_balance)
            return

        self._calculate_commissions(trade, own_funds=current_balance)

        direction = 1.0 if trade.is_long() else -1.0
        quantity = trade.quantity / trade.entry_price

        # PnL по ценам исполнения (спред/проскальзывание уже в них)
        pnl_gross = quantity * (trade.exit_price - trade.entry_price) * direction

        # PnL по сырым ценам: та же позиция, но без издержек рынка
        raw_entry = trade.raw_entry_price if trade.raw_entry_price is not None else trade.entry_price
        raw_exit = trade.raw_exit_price if trade.raw_exit_price is not None else trade.exit_price
        pnl_price = trade.quantity / raw_entry * (raw_exit - raw_entry) * direction

        # PnL после комиссий (Net)
        pnl_net = pnl_gross - trade.commission_total

        # Проценты
        pnl_percent_net = (pnl_net / trade.quantity) * 100

        # Сохраняем
        trade.pnl_price = pnl_price
        trade.pnl_after_market_costs = pnl_gross
        trade.market_cost = pnl_gross - pnl_price
        trade.pnl_gross = pnl_gross
        trade.pnl_net = pnl_net
        trade.pnl_percent = pnl_percent_net  # ✅ Используем net для метрик
        trade.pnl_abs = pnl_net

    def _calculate_split_pnl(self, trade: Trade, current_balance: float) -> None:
        """PnL of a position closed in parts (ADR-058).

        The open fee is charged once on the whole position, the close fee on
        each part's notional, and the margin on what was still borrowed each
        night. The trade result is the sum of its parts: a trade that booked two
        takes and then stopped out on the remainder is still a winner when the
        sum is above zero.
        """
        direction = 1.0 if trade.is_long() else -1.0
        mode = self.config.get("commission_mode")
        raw_entry = (
            trade.raw_entry_price if trade.raw_entry_price is not None else trade.entry_price
        )

        open_fee = calculate_trade_commissions(
            quantity=trade.quantity,
            entry_price=trade.entry_price,
            exit_price=None,
            entry_time=trade.entry_time,
            exit_time=None,
            is_long=trade.is_long(),
            own_funds=current_balance,
            mode=mode,
        ).open

        close_fee = 0.0
        gross = 0.0
        pnl_price = 0.0
        margin = 0.0
        outstanding = trade.quantity
        previous_time = trade.entry_time
        for part in trade.partials:
            notional = trade.quantity * part.fraction
            close_fee += calculate_trade_commissions(
                quantity=notional,
                entry_price=trade.entry_price,
                exit_price=part.price,
                entry_time=trade.entry_time,
                exit_time=None,
                is_long=trade.is_long(),
                own_funds=current_balance,
                mode=mode,
            ).close
            nights = margin_nights(previous_time, part.time)
            margin += calculate_margin_fee(
                outstanding, current_balance, nights, is_short=not trade.is_long()
            )
            gross += (
                notional / trade.entry_price * (part.price - trade.entry_price) * direction
            )
            pnl_price += notional / raw_entry * (part.raw_price - raw_entry) * direction
            outstanding -= notional
            previous_time = part.time

        trade.commission_open = open_fee
        trade.commission_close = close_fee
        trade.commission_margin = margin
        trade.commission_total = open_fee + close_fee + margin
        trade.pnl_price = pnl_price
        trade.pnl_after_market_costs = gross
        trade.market_cost = gross - pnl_price
        trade.pnl_gross = gross
        trade.pnl_net = gross - trade.commission_total
        trade.pnl_percent = (trade.pnl_net / trade.quantity) * 100
        trade.pnl_abs = trade.pnl_net

    
    # ═══════════════════════════════════════════════════════════
    # MFE / MAE (потенциальный TP/SL за N свечей вперёд)
    # ═══════════════════════════════════════════════════════════

    def _apply_breakeven(self, trade: Trade, candle: Candle) -> None:
        """
        Перенести SL в цену входа (безубыток), если цена close прошла
        в сторону TP на trigger_percent.

        Args:
            trade: Открытая сделка
            candle: Текущая свеча
        """
        if not getattr(self, "breakeven_enabled", False):
            return

        if trade.breakeven_triggered:
            return

        trigger = getattr(self, "breakeven_trigger_percent", 1.0)
        lock_profit = getattr(self, "breakeven_lock_profit_percent", 0.2)
        entry_price = trade.entry_price

        if trade.is_long():
            move_percent = (candle.close - entry_price) / entry_price * 100.0
            if move_percent >= trigger:
                new_sl = entry_price * (1 + lock_profit / 100.0)
                trade.sl_level = new_sl
                trade.breakeven_triggered = True
                if self.debug:
                    self.logger.debug(
                        f"BREAKEVEN LONG #{trade.trade_id}: SL moved to {new_sl:.2f} "
                        f"(+{lock_profit}%) at close={candle.close:.2f} (+{move_percent:.2f}%)"
                    )
        elif trade.is_short():
            move_percent = (entry_price - candle.close) / entry_price * 100.0
            if move_percent >= trigger:
                new_sl = entry_price * (1 - lock_profit / 100.0)
                trade.sl_level = new_sl
                trade.breakeven_triggered = True
                if self.debug:
                    self.logger.debug(
                        f"BREAKEVEN SHORT #{trade.trade_id}: SL moved to {new_sl:.2f} "
                        f"(-{lock_profit}%) at close={candle.close:.2f} (-{move_percent:.2f}%)"
                    )

    def _calculate_mfe_mae(self, trade: Trade, candles: List[Candle], lookforward: int = 5) -> None:
        """
        Рассчитать MFE (макс. потенциальная прибыль) и MAE (макс. потенциальный убыток)
        за N свечей вперёд от входа.

        Args:
            trade: Сделка
            candles: Все свечи
            lookforward: Сколько свечей вперёд смотреть (по умолчанию 5)
        """
        entry_idx = trade.entry_index
        entry_price = trade.entry_price
        end_idx = min(entry_idx + lookforward + 1, len(candles))
        window = candles[entry_idx + 1:end_idx]

        if not window:
            trade.mfe_percent = 0.0
            trade.mae_percent = 0.0
            return

        if trade.is_long():
            max_high = max(c.high for c in window)
            min_low = min(c.low for c in window)
            trade.mfe_percent = ((max_high - entry_price) / entry_price) * 100.0
            trade.mae_percent = ((entry_price - min_low) / entry_price) * 100.0
        else:  # SHORT
            min_low = min(c.low for c in window)
            max_high = max(c.high for c in window)
            trade.mfe_percent = ((entry_price - min_low) / entry_price) * 100.0
            trade.mae_percent = ((max_high - entry_price) / entry_price) * 100.0

    def _calculate_post_entry_moves(self, trade: Trade, candles: List[Candle], lookforward: int = 25) -> None:
        """
        Рассчитать движение цены после входа за N свечей.

        Для LONG: максимальное движение вверх по high.
        Для SHORT: максимальное движение вниз по low.

        Результат сохраняется в атрибуты trade:
            - post_entry_up_move (только для long)
            - post_entry_down_move (только для short)
        """
        entry_idx = trade.entry_index
        entry_price = trade.entry_price
        end_idx = min(entry_idx + lookforward + 1, len(candles))
        window = candles[entry_idx + 1:end_idx]

        if not window or entry_price == 0:
            trade.post_entry_up_move = 0.0
            trade.post_entry_down_move = 0.0
            return

        if trade.is_long():
            max_high = max(c.high for c in window)
            trade.post_entry_up_move = ((max_high - entry_price) / entry_price) * 100.0
            trade.post_entry_down_move = None
        else:  # SHORT
            min_low = min(c.low for c in window)
            trade.post_entry_down_move = ((entry_price - min_low) / entry_price) * 100.0
            trade.post_entry_up_move = None

    
    def run(self, candles: List[Candle]) -> Dict:
        """
        Запустить полный цикл стратегии.
        
        Args:
            candles: Список свечей для анализа
        
        Returns:
            Dict: {
                "signals": List[Signal],
                "trades": List[Trade],
                "stats": StrategyStats,
            }
        """
        self.logger.info(f"Running {self.name} on {len(candles)} candles...")

        # One series for both paths (T3-8b, ADR-028): warmup and zero-volume bars
        # are handled by the same function the live path calls.
        raw_count = len(candles)
        candles = prepare_candles(candles, min_bars=self.min_candles)
        if not candles:
            self.logger.warning(
                f"Insufficient data: {raw_count} candles, {self.min_candles} required"
            )
            self.signals = []
            self.trades = []
            self.stats = self.calculate_stats()
            return {"signals": [], "trades": [], "stats": self.stats}

        signals = self.detect_signals(candles)
        trades = self.execute_trades(candles)

        # SHORT уже отфильтрованы движком (allow_short); здесь убираем их из
        # self.signals, чтобы дашборд не рисовал неисполненные сигналы.
        if not self.allow_short:
            self.signals = [s for s in self.signals if s.signal_type != "BEARISH"]
            signals = self.signals

        # ✅ MFE/MAE и движение после входа для всех стратегий
        for t in trades:
            self._calculate_mfe_mae(t, candles)
            self._calculate_post_entry_moves(t, candles)
            
        stats = self.calculate_stats()

        result = {
            "signals": signals,
            "trades": trades,
            "stats": stats,
        }

        return result
