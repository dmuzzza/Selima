# Архитектура p_selima_v8.1

Документ описывает фактическое состояние кода на момент создания (см.
`docs/CHANGELOG.md`). Всё, что помечено **ДЕФЕКТ**, проверено по коду.

---

## 1. Назначение системы

Автоматизированная торговля акциями/фьючерсами/валютой на Московской бирже через
T-Invest API:

1. **Сбор данных** — свечи 30m/1h/4h/1d/1w из API в PostgreSQL.
2. **Бэктест** — прогон стратегии по истории, расчёт PnL, комиссий, метрик.
3. **Live-торговля** — по сигналу на закрытии свечи: расчёт лота, маркет-ордер,
   Take Profit (лимит), Stop Loss (стоп-лимит), запись в БД.
4. **Сопровождение** — сбор ID стоп-ордеров, сверка статусов с биржей, закрытие
   сделок в БД по факту исполнения TP/SL.
5. **Визуализация** — Dash-дашборд: свечи, индикаторы, уровни, таблица сделок.

---

## 2. Точки входа

| Файл | Роль | Запуск |
|---|---|---|
| `main.py` | smoke-тест: токен, счета, загрузка свечей | `python main.py` |
| `scheduler.py` | **production**: автоторговля, 3 задачи по приоритетам | `python scheduler.py` |
| `scheduler_notifier.py` | то же, но вместо сделок — уведомления в VK | `python scheduler_notifier.py` |
| `dashboard/app.py` | актуальный Dash-дашборд (пакет) | `python -m dashboard.app` |
| `app_dashboard.py` | **legacy** монолит-дашборд (~1800 строк), дублирует `dashboard/` | `python app_dashboard.py` |
| `reload_data.py`, `reload_data_v2.py` | загрузка/перезагрузка истории | `python reload_data_v2.py` |
| `dry_run_signal_check.py`, `dual_ma_signals*.py` | разовая проверка сигналов | вручную |
| `scripts/*`, `optimization/*`, `debug/*` | утилиты, не production | вручную |

Планировщик — единственный процесс, который пишет реальные ордера.

---

## 3. Дерево проекта

Легенда: **[C]** — ядро (production), **[T]** — инструмент/скрипт, **[L]** — legacy/архив,
**[D]** — документация/конфиг.

```
p_selima_v8.1/
├── AGENTS.md                          [D] правила и карта для AI-агентов: маршрут чтения, инварианты
├── README.md                          [D] обзор, установка, запуск, env
├── pyproject.toml                     [D] зависимости, Python 3.12, ruff/mypy/pytest
├── uv.lock                            [D] зафиксированные версии (коммитится)
├── requirements.txt                   [D] генерируется `uv export`, руками не правится
├── vendor/t_tech_investments-*.whl    [D] SDK T-Invest (официальный индекс недоступен)
├── .env.example                       [D] шаблон переменных без значений
├── .gitignore / .dockerignore         [D]
├── .github/workflows/ci.yml           [D] CI: ruff + mypy + pytest («чистый набор» + все тесты)
├── main.py                            [T] smoke-тест брокера
├── scheduler.py                       [C] автоторговля: P0/P1/P2
├── scheduler_notifier.py              [C] сигналы + VK, без сделок (~1060 строк)
├── app_dashboard.py                   [L] legacy-дашборд-монолит (~1794 строки)
├── candle_patterns.py                 [L] старый модуль паттернов в корне
├── check_data_db.py                   [T] проверка содержимого БД
├── reload_data.py / reload_data_v2.py [T] загрузка истории (v2 — актуальная)
├── export_aflt_candles.py             [T] выгрузка свечей AFLT
├── inspect_client.py                  [T] инспекция клиента API
├── dual_ma_signals.py                 [T] поиск сигналов Dual MA
├── dual_ma_signals_dashboard_aligned.py [T] то же, выравнивание с дашбордом
├── dry_run_signal_check.py            [T] проверка сигналов без торговли
├── test_check.py                      [T] скрипт-проверка загрузки свечей (не pytest)
├── test_balance_check.py              [T] проверка баланса/маржи (не pytest)
├── dual_ma_trades.csv, report.html    [L] артефакты, не код
│
├── config/                            [D]
│   ├── __init__.py
│   ├── instruments.json               [C] список инструментов: figi, ticker, enabled, timeframes
│   ├── trading_config.py              [C] лимиты: max_positions_per_account=6, min_position_size
│   ├── trading_mode.py                [C] TRADING_MODE=dry_run|live (+LIVE_CONFIRM), по умолчанию dry_run
│   ├── commissions.py                 [C] комиссии: 0.05% за операцию, маржинальные брекеты
│   ├── costs.json                     [C] издержки бэктеста по инструментам: спред/проскальзывание (ADR-016)
│   ├── dividends.json                 [C] дивидендный календарь: `last_buy_date`, `dividend_gross`,
│   │                                      `payouts` (слитые выплаты), `annotations` (status/note/
│   │                                      reference), `source: api|manual`; version 4 — 569
│   │                                      платёжных дней по 83 тикерам (ADR-025, ADR-036)
│   ├── tp_sl.json                     [C] TP/SL по стратегиям + version/sha256; нет ключа — ошибка (ADR-019)
│   ├── level_breakout.json          [C] параметры модели уровней: окно, пороги, стоп, TP, фильтры (ADR-054)
│   ├── trends_levels.json           [C] параметры стратегии trends_levels: окно и порог хода, угол линий (20–80°, масштаб 0.05 %/бар = 45°)
│   │                                    экстремумов по ТФ, мелкий масштаб (ADR-064); блок levels — break_pct,
│   │                                    слияние и охват горизонтальных уровней (ADR-066)
│   └── power_universe.json            [C] зафиксированная вселенная событийной идеи: правило,
│                                          список тикеров, sha256 списка (ADR-033); v2 — 71 тикер
│                                          после правил (а)-(б), исключения в поле `quality`
│
├── src/
│   ├── __init__.py                    пакет
│   │
│   ├── market_data/                   [C]
│   │   ├── models.py                  dataclass Candle (OHLCV + is_complete + candle_source +
│   │   │                              опциональные volume_buy/volume_sell, ADR-050)
│   │   ├── timeframe.py               Enum Timeframe: 30m/1h/4h/1d/1w → CandleInterval
│   │   ├── preparation.py             prepare_candles(): один ряд для бэктеста и live —
│   │   │                              сортировка, отбрасывание `volume <= 0`, прогрев min_bars (ADR-028)
│   │   ├── daily_load.py              [C] свечи любого ТФ фиксированными чанками: `plan_chunks()`,
│   │   │                              `default_chunk_settings()` (1d/1w — 3 года и 10 дней,
│   │   │                              1h/4h/30m — 89 дней и 3 дня по лимитам API), `load_range()`;
│   │   │                              аддитивная загрузка через upsert (ADR-036)
│   │   ├── history_manager.py         PostgreSQL: чтение/запись свечей, дедупликация, кэш
│   │   ├── data_updater.py            обёртка: full_reload(), incremental_update(), instruments.json
│   │   └── candle_loader.py           загрузка свечей (вспомогательный)
│   │
│   ├── strategies/                    [C]
│   │   ├── base_strategy.py           BaseStrategy, Signal, Trade, StrategyStats + PnL/комиссии/MFE/MAE;
│   │   │                                  PartialExit, Trade.partials/closed_fraction и
│   │   │                                  `_calculate_split_pnl` — PnL и комиссии по долям (ADR-058)
│   │   ├── strategy_registry.py       `@register_strategy` + ленивое автообнаружение пакетов (ADR-014)
│   │   ├── strategy_factory.py        StrategyFactory.create(code, timeframe, config, debug)
│   │   ├── indicators_builder.py      SMA/EMA/MA Adaptive/RSI/MACD/BB/ATR/Stochastic
│   │   ├── indicators_config.py       периоды индикаторов
│   │   ├── levels_builder.py          построение уровней поддержки/сопротивления
│   │   ├── levels_config.py           параметры кластеризации уровней
│   │   ├── levels_detector.py         детектор экстремумов v1 (устарел)
│   │   ├── levels_detector_v4.py      v4 (устарел)
│   │   ├── levels_detector_v5.py      v5 — используется дашбордом
│   │   ├── levels_detector_debug.py   отладочная версия
│   │   ├── extremums_config.py        параметры экстремумов
│   │   ├── patterns_config.py         конфиг свечных паттернов
│   │   ├── sma_crossover_strategy.py  [L] старая версия SMA-стратегии
│   │   ├── sma_crossover_config.py    [L] её конфиг
│   │   ├── candle_pattern_strategy.py [L] старая версия паттернов
│   │   ├── simple_ma_strategy.py      [L] простой пример стратегии
│   │   ├── mfi_bb_strategy.txt        [L] стратегия в виде текста, не кода
│   │   ├── sma_crossover/             [C] пакет: config.py, strategy.py, signal_validator.py
│   │   ├── _template/                 [C] шаблон новой стратегии: config.py, strategy.py (в реестр не попадает)
│   │   ├── _null_entry/               [C] случайные детерминированные входы — контроль движка, не торгуется (ADR-020)
│   │   ├── anomaly_reversal/          [C] H2a: пакет config.py, strategy.py — detect_signals по правилам
│   │   │                                  ADR-038, выходы через by_rule; live запрещён кодом (T2-28)
│   │   ├── level_breakout/             [C] пробой горизонтального уровня: config.py, strategy.py —
│   │   │                                  причинная сборка уровней, выходы через by_rule; live запрещён (ADR-054)
│   │   ├── trends_levels/              [C] стратегия (ADR-064…067): config.py,
│   │   │                                  extrema.py (причинные экстремумы по телам, `confirm = run_end + window`),
│   │   │                                  lines.py (трендовые линии между экстремумами одного вида,
│   │   │                                  угол 20–80° от данных, пробой противоположной свечой,
│   │   │                                  одно штриховое продолжение на вторую точку до пробоя, ADR-065;
│   │   │                                  горизонтальные уровни и зоны — причинный build_causal_structure
│   │   │                                  (только геометрия, без сделок), ADR-066),
│   │   │                                  signals.py (сигнал — пробой штриховой линии, один на бар,
│   │   │                                  без look-ahead, ADR-067), strategy.py (detect_signals +
│   │   │                                  entry_bar — вход только на будничном баре), indicators.py
│   │   │                                  (EMA, Wilder RSI, MACD, объём), analysis.py (окно 30 будничных
│   │   │                                  свечей: MFE/MAE, свечи роста/падения, закрытие, факторы),
│   │   │                                  report.py + report_template.html — HTML-отчёт о направлении,
│   │   │                                  page.py + page_template.html — страница «свечи, экстремумы,
│   │   │                                  трендовые линии и уровни» (выходные бары исключены из ряда и
│   │   │                                  графика); trends_levels.html, trends_levels_data.json,
│   │   │                                  trends_levels_report.html, trends_levels_report_data.json
│   │   │                                  генерируются и в git не идут
│   │   └── dual_ma_crossover_after_testing/  [C] пакет: config.py (TP/SL по тикерам), strategy.py
│   │
│   ├── sma_crossover/                 [L] КОПИЯ src/strategies/sma_crossover/ (идентична)
│   │
│   ├── candle_patterns/               [L] паттерны: config, strategy, signal_validator, patterns/
│   │
│   ├── brokers/                       [C]
│   │   ├── base.py                    AbstractBroker: get_accounts, get_candles, ...
│   │   ├── sdk_broker.py              TinkoffSDKBroker (t_tech.invest.Client)
│   │   ├── broker_factory.py          BrokerFactory.create("sdk"|"grpc")
│   │   ├── account_info.py            информация о счёте
│   │   ├── position_calculator.py     расчёт размера позиции по свободной марже
│   │   ├── position_manager.py        TradeParameters: лоты, lot_value, маржа, лимит позиций
│   │   └── trade_executor.py          маркет-ордер + TP (лимит) + SL (стоп-лимит)
│   │
│   ├── trading/                       [C]
│   │   ├── models.py                  LiveTrade, TradeStatus, OrderType, build_signal_key()
│   │   ├── repository.py              LiveTradeRepository (SQLite, legacy)
│   │   ├── stop_order_models.py       StopOrderRecord, StopOrderStatus
│   │   ├── stop_order_repository.py   StopOrderRepository (SQLite, legacy)
│   │   ├── pg_repository.py           PgLiveTradeRepository / PgStopOrderRepository (PostgreSQL);
│   │   │                              create_pending_if_absent() — идемпотентность по signal_key
│   │   ├── orchestrator.py            TradingOrchestrator.process_signals()
│   │   ├── account_selector.py        LONG/SHORT → account_id из env
│   │   ├── order_collector.py         сбор ID стоп-ордеров после открытия
│   │   ├── pending_recovery.py        дозакрытие зависших PENDING по состоянию биржи (ADR-013)
│   │   └── reconciler.py              сверка API → БД, закрытие сделок
│   │
│   ├── analytics/strategy_analyzer.py [C] метрики, интерпретация, отчёт по результату стратегии
│   ├── backtest/
│   │   ├── simulator.py               [C] TradeSimulator, SizingRules — единый цикл TP/SL
│   │   │                                  (SL-first, гэпы по open, exit_time = конец бара,
│   │   │                                  уровни от сырого open, ADR-012/ADR-017);
│   │   │                                  частичные выходы: `_apply_fill` пишет PartialExit и
│   │   │                                  средневзвешенный выход на последней части,
│   │   │                                  `_try_entry` кладёт ExitPlan правила в Trade (ADR-058)
│   │   ├── split_report.py            [C] отчёт сплита: TradeRow (признаки на баре входа),
│   │   │                                  Summary, by_month/by_year/by_ticker/by_timeframe,
│   │   │                                  feature_compare (win против loss, z и lift),
│   │   │                                  buckets (квантили признака), три слоя PnL (ADR-060)
│   │   ├── exit_policy.py             [C] ExitPolicy (протокол) + PercentExitPolicy, резолв
│   │   │                                  TP/SL из config/tp_sl.json, MissingExitPolicyError (ADR-019);
│   │   │                                  ByRuleExitPolicy — режим by_rule без процентов (ADR-038)
│   │   ├── exit_rules.py              [C] BarExitRule + TimeStopExitRule: выход по времени и
│   │   │                                  стоп по закрытию с исполнением на следующем открытии
│   │   │                                  (H2a, ADR-038); exit_rule=None — прежний путь TP/SL;
│   │   │                                  ExitFill.fraction/ExitPlan, LevelSplitTakeRule
│   │   │                                  (`level_split_tp`): три равные части, тейки — равные
│   │   │                                  шаги от входа, стоп в безубыток после TP1 и в плюс
│   │   │                                  после TP2, стоп закрывает только остаток (ADR-058)
│   │   ├── costs.py                   [C] CostModel: спред (½ на сторону), проскальзывание,
│   │   │                                  tp_penalty (чувствительность), метки GROSS/NET (ADR-016)
│   │   ├── dividends.py               [C] дивидендный календарь: отсечка по `last_buy_date` и режиму
│   │   │                                  расчётов (T+1 с 2023-07-31), сопоставление с падением,
│   │   │                                  статусы applied/no_gap_match/not_paid/future/out_of_history,
│   │   │                                  покрытие (ADR-025, ADR-030)
│   │   ├── evaluate.py                [C] `evaluate`: MDE с мощностью 0.80, пять исходов
│   │   │                                  (`underpowered`), обрезка запечатанного периода,
│   │   │                                  Markdown-отчёт (ADR-032)
│   │   ├── event_study.py             [C] событийная мощность: окна `D−N…D` из дивидендного
│   │   │                                  календаря, окно в будних сессиях (weekend-бары не
│   │   │                                  считаются, ADR-035), фильтры (история, sealed,
│   │   │                                  declared_date, not_paid), безусловная σ скользящих
│   │   │                                  доходностей, placebo-окна (сдвиг 20–60 сессий), ICC
│   │   │                                  по сезонам, выбор уровня кластеризации (ADR-033)
│   │   ├── walk_forward.py            [C] окна train/test, отбор параметров на train, OOS-прогон (ADR-015)
│   │   ├── null_test.py               [C] контроль движка: случайные входы должны терять издержки (ADR-020)
│   │   ├── heatmap.py                 [C] сетка TP/SL: плато или одна точка, пороги из validation.json (ADR-021)
│   │   ├── hypothesis_log.py          [C] append-only журнал гипотез с хеш-цепочкой (prev_hash):
│   │   │                                  бюджет 20 идей, grid_cells для screening, sealed_access (ADR-029)
│   │   ├── portfolio.py               [C] мультиинструмент: одно правило, независимые счета, блочный bootstrap (ADR-022)
│   │   ├── verdict.py                 [C] единый вердикт: входы, упорядоченные гейты, Markdown (ADR-023)
│   │   ├── universe_quality.py        [C] правила исключения вселенной: (а) мало событий, (б)
│   │   │                                  applied_share только по событиям ≥ 2σ, (в) мало баров;
│   │   │                                  три числа n_checkable (≥ 4 / 1–3 / 0) для открытого
│   │   │                                  пункта ADR-033 п. 17; пометки: обрыв ряда, пропуск > 20
│   │   │                                  дней вне остановки 2022, движения > 20% со сплит-подобными
│   │   ├── weekend.py                 [C] weekend-бары: три группы сделок, микроструктура против будней,
│   │   │                                  гэп через выходные суммой сессий, расписание брокера (ADR-031)
│   │   ├── anomaly_reversal.py        [C] H2a: правила реверсии после аномального часового бара и
│   │   │                                  счётчики без доходностей: ATR20/медиана до t, часы сессии,
│   │   │                                  одна сессия, SL по закрытию, σ трёхбарной доходности (ADR-038)
│   │   ├── level_breakout.py            [C] причинная сборка уровней, зон и пробои:
│   │   │                                  экстремум виден с member + window, цена — среднее
│   │   │                                  подтверждённых участников (ADR-054); близкие
│   │   │                                  уровни одного вида — одна зона [lo, hi] с пробоем
│   │   │                                  по границе: `CausalZone`, `build_causal_structure`
│   │   │                                  (ADR-057); линия меняется с каждым участником,
│   │   │                                  поэтому `CausalBand`/`build_causal_bands` хранят
│   │   │                                  все версии банд с временем жизни
│   │   │                                  [confirmed_index, end_index) (ADR-059)
│   │   ├── causality.py               [C] аудит причинности: префикс-инвариант, причинность исполнения, паритет live/backtest (ADR-055)
│   │   ├── lookahead_ast.py           [C] AST-префильтр look-ahead: shift(-1), center=True, bars[i + 1], max/min по всему ряду (ADR-055)
│   │   └── backtester.py              [L] отдельный движок бэктеста (не используется стратегиями)
│   ├── storage/models.py              [L] устаревшая ORM-модель "marketdata"
│   ├── visualization/
│   │   ├── candles_chart.py           [C] статический HTML-график для ручных гипотез:
│   │   │                                  свечи, объём, сигналы, сделки (hover: pnl, bps,
│   │   │                                  exit_reason), конечные TP/SL, экс-даты, weekend-бары
│   │   │                                  (чёрная перекраска свечей по умолчанию, `weekend_style`),
│   │   │                                  произвольные линии-оверлеи, точечные слои (`MarkerOverlay`),
│   │   │                                  горизонтальная сетка по круглым ценам (`price_levels`)
│   │   │                                  и мульти-ТФ фигура с выпадающим списком
│   │   │                                  (`build_multi_figure`);
│   │   │                                  `summary_line()`, `write_html()` с инструментами
│   │   │                                  рисования (ADR-039, ADR-041)
│   │   ├── swings.py                  [C] экстремумы по телам свечей: пивоты со строгим
│   │   │                                  сравнением по `left`/`right` барам, отсев мелких
│   │   │                                  ZigZag-порогом, `provisional` у последнего (ADR-041)
│   │   ├── split_dashboard.py         [C] самодостаточный HTML-дашборд отчёта сплита:
│   │   │                                  KPI, SVG помесячно и equity, таблицы, аудит (ADR-060)
│   │   ├── level_breakout_payload.py [C] payload рабочей страницы уровней: причинные
│   │   │                                  уровни и зоны стратегии (build_causal_structure)
│   │   │                                  + бары, экстремумы, minor в формате страницы
│   │   │                                  (level_breakout_payload.py, ADR-056, ADR-057)
│   │   ├── situation.py               [C] снимок ситуации: экстремумы по телам (окно 15,
│   │   │                                  ход 0.8/1.5/2.5%), уровни до первого уверенного
│   │   │                                  пробоя (0.1/0.3/0.5% от цены линии) и склейка
│   │   │                                  близких уровней по средней (`merge_levels`):
│   │   │                                  полоса цены 0.4% и не дальше 150 баров по
│   │   │                                  времени (`max_span_bars`) (ADR-042, ADR-049);
│   │   │                                  уровни строятся без выходных и плоских
│   │   │                                  аукционных баров, будний `candle_source == 2` —
│   │   │                                  дилерский сеанс — торговый (`is_anomalous_bar`,
│   │   │                                  `trading_candles`, `restore_extrema`,
│   │   │                                  `restore_levels`, ADR-051, ADR-053);
│   │   │                                  склейка: сначала ценовая полоса (`_band_span`),
│   │   │                                  внутри — по времени; пробой между точками рвёт
│   │   │                                  группу (`_group_time_ordered`, ADR-052, ADR-053)
│   │   ├── situation_levels_template.html  [C] рабочая страница уровней: Canvas + JS-модель breakoutTrades,
│   │   │                                  плейсхолдер __DATA__; payload в out/ (ADR-056);
│   │   │                                  зона — полупрозрачный бирюзовый прямоугольник
│   │   │                                  [lo, hi], одиночный уровень — линия (ADR-057);
│   │   │                                  тейк в три равные части: полки и подписи TP1/TP2/TP3,
│   │   │                                  ступенька стопа, части в списке и отчёте (ADR-058);
│   │   │                                  фильтры тикер/ТФ/только живые, зум, список уровней
│   │   ├── situation_template.html    [C] самодостаточная страница снимка: Canvas + vanilla JS,
│   │   │                                  без CDN; фильтры тикер/ТФ/только живые, зум, список
│   │   │                                  уровней, EMA 100/150/200, хоткеи (ADR-042, ADR-043);
│   │   │                                  слой зон отключён (ADR-046), по умолчанию включены
│   │   │                                  «паттерны», «только паттерны», «TP/SL» и EMA 100/150/200
│   │   ├── zones.py                   [C] зоны консолидации: пара экстремумов по телам,
│   │   │                                  касания с балансом, конец — уверенный пробой;
│   │   │                                  `find_zones`, `dedupe`, `prune`, `select_zones` (ADR-043);
│   │   │                                  в снимке ситуации не используются — код отключён (ADR-046)
│   │   ├── doji.py                    [C] дожи среди экстремумов по телам: `body / range ≤ 0.1`,
│   │   │                                  тени не важны, дубль major побеждает (ADR-044)
│   │   ├── patterns.py                [C] свечные паттерны по ТЗ: `atr()` (Уайлдер, сдвиг на бар),
│   │   │                                  `sma()`, `find_patterns()` — 25 формаций от 1 до 5 свечей,
│   │   │                                  тренд-предусловие на баре перед формацией (ADR-045);
│   │   │                                  `is_non_trading_bar()`, `split_non_trading()` — формация,
│   │   │                                  задевшая выходной или праздничный бар, отбрасывается (ADR-046)
│   │   ├── trade_plan.py               [C] тестовые TP/SL по паттернам: вход по открытию бара после
│   │   │                                  триггера, стоп за экстремумом всех баров формации + запас
│   │   │                                  в bps, тейк `вход ± mult·R` (1h ×2, 4h ×3, 1d ×4),
│   │   │                                  SL-first в одной свече, лимит баров с меткой `open`;
│   │   │                                  `plan_trades`, `summarize_trades`, публичный `walk_exit`
│   │   │                                  с `stop=None`/`take=None` (ADR-047, ADR-048)
│   │   ├── pattern_audit.py            [C] screening «почему так много стопов»: признаки
│   │   │                                  сигнального бара (`bar_features`, `CONDITIONS`),
│   │   │                                  матрица по индикаторам и формациям, инверсия сигнала
│   │   │                                  (`mirror_plan`/`inversion_rows`), экскурсии в R,
│   │   │                                  сетка выходов по ATR, случайные входы как пол шума
│   │   │                                  (`random_baseline`), тайминг выходов, судьба
│   │   │                                  незакрытых (`open_fate`) (ADR-048)
│   │   ├── pattern_audit_report.py      [C] самодостаточная HTML-страница аудита:
│   │   │                                  вкладки «Лонги»/«Шорты», KPI, выводы из payload,
│   │   │                                  полоса шума против реального win rate, матрицы
│   │   │                                  со стековым баром, heatmap сетки, бары тайминга,
│   │   │                                  сортировка таблиц по клику; без CDN (ADR-048)
│   │   └── adaptive_ma.py             [C] `sma()` + `ema()` + `deadband_ma()`: MA с мёртвой
│   │                                      зоной, режимы pairwise / cumulative, причинный
│   │                                      фильтр (ADR-040); `ema()` — EMA 100/150/200 снимка
│   └── utils/
│       ├── crypto.py                  [C] Fernet: encrypt/decrypt/hash account_id
│       └── masking.py                 [C] mask_account_id() для логов
│
├── tests/                             [C] pytest
│   ├── test_strategy_contract.py      контракт BaseStrategy: live-методы, паритет сигналов
│   ├── test_trading_mode.py           разбор TRADING_MODE / LIVE_CONFIRM
│   ├── test_signal_idempotency.py     signal_key: стабильность, повторный сигнал не создаёт сделку
│   ├── test_pending_recovery.py       дозакрытие зависших PENDING (ADR-013)
│   ├── test_trade_simulator.py        TradeSimulator: вход/TP/SL/гэпы/размер позиции/entry_filter
│   ├── test_walk_forward.py           walk-forward: окна, изоляция параметров, warmup, пропуск окон
│   ├── test_costs.py                  издержки: спред/проскальзывание, TP-лимитка, конфиг, GROSS/NET
│   ├── test_exit_policy.py            TP/SL: резолв из tp_sl.json, ошибки без дефолтов, хеш конфига
│   ├── test_exit_rules.py             BarExitRule: выход по времени, стоп по закрытию на следующем
│   │                                  открытии, режим by_rule, exit_rule=None байт-в-байт прежний
│   ├── test_anomaly_reversal.py       H2a-правила счёта: допуск сигнала, стоп, окно, отсутствие средних
│   ├── test_anomaly_reversal_strategy.py  стратегия H2a: сигнал на закрытии t, вход на открытии t+1,
│   │                                  паритет с счётчиком, запрет live, scheduler не подключает
│   ├── test_level_breakout.py         стратегия уровней: причинная сборка,
│   │                                  зоны (один сигнал, стоп за границей, префикс-инвариант),
│   │                                  фильтры, префикс-инвариант, правило level_stop_tp;
│   │                                  версии банд и их время жизни, префикс-инвариант
│   │                                  сигналов через `prefix_invariance_violations` (ADR-059)
│   ├── test_level_split_tp.py         сплит-тейк (ADR-058): лестница от входа, встречный
│   │                                  уровень, доли и переносы стопа, стоп первым в баре,
│   │                                  open-fee один раз, префикс-инвариант частей, аудит
│   ├── test_split_report.py      отчёт сплита: метрики, разрезы, признаки на баре входа
│   │                             (будущие бары не двигают), дашборд (ADR-060)
│   ├── test_causality.py         аудит причинности: канарейки look-ahead (следующий бар, объём бара входа, глобальный максимум), исполнение, паритет
│   ├── test_check_strategy.py    scripts/check_strategy.py: сэмплирование префиксов, три проверки среза
│   ├── test_level_breakout_payload.py  payload страницы уровней: ключи среза (в т.ч. zones),
│   │                                  pts, breakP = close пробойного бара, --no-data
│   ├── test_situation_levels.py  сборка страницы уровней: подстановка payload, ошибки плейсхолдера/JSON/ключей
│   ├── test_trends_levels.py     стратегия trends_levels (ADR-064…067): причинные экстремумы, трендовые линии
│   │                                  (confirm = конец серии равных тел + window, префикс-инвариант,
│   │                                  аномальные бары), конфиг по ТФ, контракт стратегии и паритет путей,
│   │                                  страница без механики уровней; сигналы пробоя и отложенный вход
│   │                                  через выходные, индикаторы, изучение направления и отчёт
│   ├── test_lookahead_ast.py     AST-префильтр: каждое правило на паттерне и на честном коде, пакет level_breakout — 0 high
│   ├── test_null_test.py              null-тест: случайные входы, контроль без издержек, вердикты
│   ├── test_heatmap.py                heatmap: скоринг в bps, все ветки плато, train-изоляция, отчёты
│   ├── test_hypothesis_log.py         журнал гипотез: append-only, глобальный счётчик, квартальный бюджет
│   ├── test_portfolio.py              мультиинструмент: фингерпринты, пул, блоки, гэпы, вердикты
│   ├── test_verdict.py                вердикт: каждый гейт, порядок групп, флаги, отсутствие входов
│   ├── test_dividends.py              дивиденды: отсечка по режиму расчётов (до/после T+1), неторговый
│   │                                  день, сопоставление с падением, статусы not_paid/future/
│   │                                  out_of_history, покрытие, sha256, `payouts`, `annotations`
│   ├── test_fetch_dividends.py        слияние выплат с одной экс-датой, детерминизм, отпечаток сырого ответа
│   ├── test_weekend.py                weekend-бары: классификация сделок, окно по тикеру, микроструктура,
│   │                                  сумма гэпа по сессиям, расхождения расписания, правило ветки 2
│   ├── test_strategy_stats.py         StrategyStats: две базы доходности, engaged-капитал, деление на ноль
│   ├── test_sharpe_zscore.py          Sharpe/Z-score: порядок реализации, окно, пороги и причины None
│   ├── test_scheduler_signal_lookup.py один вызов detect_signals за цикл обработки инструмента
│   ├── test_pnl_baseline.py           baseline: пропуски по status, суммы и счётчики, compare с n/a
│   ├── test_daily_load.py             чанки дневной загрузки: покрытие стыка, отсутствие дублей и дыр,
│   │                                  повторный прогон, аддитивность по старым барам (ADR-036)
│   ├── test_load_history_skip.py      продолжение загрузки по базе (`--skip-existing`) и путь записи:
│   │                                  одна повторная попытка, затем ошибка чанка в `LoadStats.errors`
│   │                                  вместо молчаливого `ok` (ADR-037)
│   ├── test_instrument_config.py      `enabled: false` виден исследовательским скриптам и скрыт от
│   │                                  отчётов, резолв FIGI (class_code, неоднозначность, торгуемость),
│   │                                  добавление записей без правки существующих (ADR-036)
│   ├── test_universe_quality.py       правила (а)-(в), порог 2σ в правиле (б), пометки (обрыв ряда,
│   │                                  пропуск, неподтверждённые годы, движения > 20%, сплит-подобные),
│   │                                  порядок и разделение вселенной, отчёт, запись v2 (ADR-033 п. 15–16)
│   ├── test_allow_short_parity.py     backtest и live одинаково соблюдают allow_short
│   ├── test_backtest_live_parity.py   паритет решений: сигнал на каждом баре, направление, проценты
│   │                                  TP/SL, бар сигнала, одна позиция, идемпотентность; список
│   │                                  исключений KNOWN_DIVERGENCES (ADR-027); общая подготовка
│   │                                  свечей и отсутствие entry_filter (ADR-028)
│   ├── test_chart.py                  график: слои, число маркеров, weekend по MSK-дню недели,
│   │                                  экс-бар, пустой ряд, by_rule без TP/SL, оверлеи, запись HTML (ADR-039)
│   ├── test_adaptive_ma.py            адаптивная MA: прогрев, оба режима сглаживания, проход
│   │                                  большого шага, причинность, валидация (ADR-040)
│   ├── test_swings.py                 экстремумы по телам: тело против тени, строгое
│   │                                  сравнение, внешний бар, ZigZag-отсев, замена более
│   │                                  экстремальным, `provisional`, слои маркеров (ADR-041)
│
├── dashboard/                         [C] актуальный дашборд
│   ├── app.py                         точка входа: Dash, init data layer
│   ├── config.py                      TIMEFRAME_MAP, LEVELS_CONFIG, MIN_CANDLES_FOR_STRATEGY
│   ├── data.py                        доступ к HistoryManager, маппинг ticker↔figi
│   ├── compute.py                     прогон стратегии, подготовка сделок
│   ├── callbacks.py                   регистрация Dash-callback'ов
│   └── ui/{components,chart_builder,layout}.py   компоненты, графики (881 строка), layout
│
├── migrations/                        [T] ручные миграции (SQLite: add_hash, lot_size, position_id,
│                                          stop_orders, constraint; PostgreSQL: add_signal_key,
│                                          add_volume_buy_sell)
├── scripts/                           [T] экспорт сделок/свечей, отчёт, top10 по объёму,
│                                          таблица FIGI, проверка constraint,
│                                          __init__.py — пакет, чтобы evaluate переиспользовал раннеры verdict,
│                                          pnl_baseline.py (baseline PnL до/после правок движка),
│                                          walk_forward.py (OOS-оценка TP/SL),
│                                          cost_audit.py (разложение Δ PnL по слоям, bootstrap-CI),
│                                          trade_set_snapshot.py (набор сделок: индексы входа/выхода, PnL),
│                                          null_test.py (случайные входы против издержек, ADR-020),
│                                          heatmap.py (сетка TP/SL: плато, Markdown + CSV, ADR-021),
│                                          portfolio_run.py (мультиинструмент: пул, блочный bootstrap, ADR-022),
│                                          fetch_dividends.py (выгрузка дивидендов: сверка FIGI, слияние
│                                          выплат с одной экс-датой, слой annotations, ADR-025),
│                                          verdict.py (единый вердикт: сборка входов, Markdown + JSON, ADR-023),
│                                          evaluate.py (идея → вердикт: MDE с мощностью, поправка из журнала,
│                                          запечатанный OOS, --dry-run, --record-legacy, --power-only, ADR-032/033),
│                                          weekend_audit.py (weekend-бары: группы сделок, микроструктура,
│                                          расписание брокера, ADR-031),
│                                          chart.py (статический HTML-график для ручных гипотез:
│                                          ряд из `prepare_candles()`, сигналы/сделки/экс-даты/
│                                          weekend-бары, --tickers, --tf (список ТФ → один файл
│                                          с переключателем), --swings/--swing-thresholds
│                                          (экстремумы по телам, ADR-041), --weekend-style,
│                                          --price-grid (сетка по круглым ценам), --max-bars,
│                                          --offline, ADR-039),
│                                          situation.py (снимок ситуации: экстремумы по телам
│                                          на торговом ряду без выходных и плоских баров
│                                          (ADR-051, ADR-053), уровни до уверенного пробоя,
│                                          дожи в экстремумах,
│                                          свечные паттерны и режим «только паттерны», тестовые
│                                          TP/SL со вкладкой «Сигналы» и Win Rate, один HTML;
│                                          --doji-ratio/--no-patterns/--no-pattern-holidays/
│                                          --sl-pad-bps/--trade-bars/--no-trades,
│                                          зоны консолидации отключены — ADR-042…ADR-047),
│                                          situation_levels.py (рабочая страница уровней: БД ->
│                                          причинные уровни стратегии -> payload ->
│                                          out/situation_levels.html; --tickers/--tf/--bars/--no-data,
│                                          ADR-056),
│                                          level_split_report.py (отчёт сплита на полной
│                                          истории: 20 тикеров × 1h/4h, split против single,
│                                          комиссии ALL + costs, JSON + HTML-дашборд; ADR-060),
│                                         check_strategy.py (аудит причинности стратегии на реальных свечах:
│                                         префикс-инвариант, исполнение, паритет live/backtest;
│                                         --strategy/--tf/--tickers/--bars/--prefixes/--parity, ADR-055),
│                                          pattern_audit.py (screening «почему так много стопов»:
│                                          матрица по индикаторам и формациям, инверсия сигнала,
│                                          экскурсии в R, сетка ATR-стопов, случайные входы как
│                                          пол шума, тайминг выходов, судьба незакрытых;
│                                          --tickers/--tf/--bars/--trials/--extension/--min-trades,
│                                          отчёт в out/pattern_audit.md + .json + .html, ADR-048),
│                                          tickers_figi_table.py (резолв FIGI: class_code TQBR,
│                                          торгуемость, неоднозначность — ошибка; --write добавляет
│                                          новые тикеры как enabled=false, ADR-036),
│                                          load_history.py (любой ТФ с фиксированной даты чанками
│                                          по лимитам API, аддитивно, ADR-036),
│                                          universe_quality.py (правила (а)-(в), три числа
│                                          n_checkable, пометки ряда, движения > 20%, запись
│                                          вселенной v2, ADR-033 п. 15–17),
│                                          clean_check.ps1 (ruff/mypy/pytest в чистом worktree: без .env и
│                                          игнорируемых каталогов — проверка перед пушем)
├── optimization/                      [T] grid_tp_sl_dual_ma.py, optimize_macd_plus.py,
│                                          _check_db.py, tz_ml_optimization.md (ТЗ на ML)
├── debug/                             [T] debug_margin.py, debug_instrument.py
├── archive/                           [L] старый дашборд, web_dashboard, marketdata.db
├── data/live_trades.db                SQLite со сделками (в .gitignore)
├── logs/                              логи (в .gitignore)
├── journal/                           [D] append-only журнал гипотез с хеш-цепочкой (ADR-029)
│   ├── hypotheses.jsonl               одна строка JSON на запись; prev_hash связывает строки; коммитится
│   └── README.md                      правила счёта (идеи vs grid_cells), бюджет, проверка цепочки
├── docs/reference/                    [D] эталонные отчёты, воспроизводимые одной командой
│   └── evaluate_rejected_dual_ma.md   `rejected` при планке 25 bps: калибровка ветки (ADR-032)
├── sdk_t_bank_docs/                   [D] локальная копия документации T-Invest API —
│   │                                      источник истины по методам, полям и ошибкам
│   ├── services/                      обзор сервисов (index.mdx) и папки по сервисам
│   │   ├── accounts/                  счета, маржинальные показатели, пользователи, переводы
│   │   ├── instruments/               инструменты, расписание торгов, купоны, ФГО
│   │   ├── operations/                операции, портфель, позиции, стрим операций
│   │   ├── orders/                    заявки, асинхронные заявки, стрим состояний
│   │   ├── quotes/                    котировки, свечи, стаканы, история, техиндикаторы
│   │   └── stop-orders/               стоп-заявки
│   └── errors/api_errors.json         коды и описания ошибок API
└── docs/                              [D] эта документация
```

---

## 4. Компоненты и связи

```mermaid
flowchart TD
    subgraph Entry["Точки входа"]
        S[scheduler.py]
        SN[scheduler_notifier.py]
        D[dashboard/app.py]
        M[main.py]
    end

    subgraph Core["Ядро src/"]
        DU[DataUpdater]
        HM[HistoryManager]
        REG[StrategyRegistry + Factory]
        STR[BaseStrategy]
        IND[IndicatorsBuilder]
        AS[AccountSelector]
        ORC[TradingOrchestrator]
        PM[PositionManager]
        TE[TradeExecutor]
        COL[OrderCollector]
        REC[TradingReconciler]
    end

    subgraph Store["Хранилища"]
        PG[(PostgreSQL<br/>market_data, live_trades, stop_orders)]
        SQ[(SQLite<br/>live_trades, stop_orders)]
    end

    API[[T-Invest API]]

    S --> DU --> HM --> PG
    S --> REG --> STR
    S --> AS
    S --> ORC
    S --> COL
    S --> REC
    SN --> S
    D --> HM
    D --> REG
    M --> HM

    STR --> IND
    ORC --> PM --> API
    ORC --> TE --> API
    ORC --> SQ
    COL --> SQ
    REC --> SQ
    REC --> API
    HM --> API
```

По умолчанию и `scheduler.py`, и `scheduler_notifier.py` пишут сделки и стоп-ордера в
PostgreSQL (`PgLiveTradeRepository` / `PgStopOrderRepository`). SQLite-репозитории
(`repository.py`, `stop_order_repository.py`) остались только для legacy-скриптов и
локальных проверок.

### Ключевые зависимости

| Компонент | Зависит от | Используется в |
|---|---|---|
| `BaseStrategy` | `Candle`, `config.commissions`, `exit_policy` | все стратегии, `StrategyFactory` |
| `TradeSimulator` | `Candle`, `Signal`, `Trade`, `CostModel`, `ExitPolicy` | `BaseStrategy.execute_trades()` |
| `ExitPolicy` (`exit_policy.py`) | `config/tp_sl.json` | `TradeSimulator`, `BaseStrategy` |
| `LevelBreakout` (`level_breakout.py`) | `src/visualization/situation.py` (экстремумы, торговые бары), `config/level_breakout.json` | `level_breakout`-стратегия (ADR-054) |
| `TrendsLevels` (`trends_levels/extrema.py`, `lines.py`, `signals.py`, `analysis.py`, `report.py`, `page.py`) | `src/visualization/situation.py` (`find_body_extrema`, `trading_candles`), `config/trends_levels.json`, `config/tp_sl.json` | `trends_levels`-стратегия, её страница и отчёт о направлении (ADR-064…067) |
| `WalkForward` / `Heatmap` (`walk_forward.py`, `heatmap.py`) | runner стратегии, `config/validation.json` | `scripts/walk_forward.py`, `scripts/heatmap.py` |
| `Portfolio` (`portfolio.py`) | runner стратегии, `config/portfolio.json`, `config/costs.json` | `scripts/portfolio_run.py` |
| `Dividends` (`dividends.py`) | `config/dividends.json`, `config/validation.json` (секция `dividends`), свечи | `portfolio.py`, `scripts/portfolio_run.py`, `scripts/verdict.py` |
| `Verdict` (`verdict.py`) | `IntervalResult`-входы от `portfolio.py`, `heatmap.py`, `null_test.py`, `config/validation.json` (секция `verdict`) | `scripts/verdict.py` |
| `Evaluate` (`evaluate.py`) | `verdict.py`, `hypothesis_log.py`, `config/validation.json` (секция `evaluate`) | `scripts/evaluate.py` |
| `EventStudy` (`event_study.py`) | `dividends.py` (`find_ex_bar`), `config/dividends.json`, свечи, `config/validation.json` (секция `evaluate`) | `scripts/evaluate.py --power-only [--placebo-icc]` (ADR-033; окно в будних сессиях — ADR-035) |
| `Weekend` (`weekend.py`) | `PooledTrade`/`block_bootstrap` из `portfolio.py`, свечи, `config/validation.json` (секция `weekend` + `min_sample_trades`) | `scripts/weekend_audit.py` |
| `HypothesisLog` (`hypothesis_log.py`) | `journal/hypotheses.jsonl` | `scripts/evaluate.py` (T2-25), отчёты |
| `CandlesChart` (`candles_chart.py`) | `Candle`, `Signal`, `Trade`, `config/costs.json` (через CLI) | `scripts/chart.py` (ADR-039) |
| `CostModel` (`costs.py`) | `config/commissions.py`, `config/costs.json` | `TradeSimulator`, `scripts/*` |
| `StrategyFactory` | `strategy_registry` | scheduler, dashboard |
| `HistoryManager` | `AbstractBroker`, SQLAlchemy | `DataUpdater`, dashboard, скрипты |
| `DataUpdater` | `HistoryManager`, `BrokerFactory`, `instruments.json` | scheduler |
| `TradingOrchestrator` | `PositionManager`, `TradeExecutor`, `LiveTradeRepository` | `strategy.execute_live_trades()` |
| `OrderCollector` | `LiveTradeRepository`, `StopOrderRepository`, API | scheduler (P1) |
| `TradingReconciler` | оба репозитория, API | scheduler (P2, startup) |
| `AccountSelector` | env | scheduler |

---

## 5. Поток данных стратегии

```mermaid
sequenceDiagram
    participant SCH as scheduler
    participant HM as HistoryManager
    participant ST as Strategy
    participant ORC as TradingOrchestrator
    participant PM as PositionManager
    participant TE as TradeExecutor
    participant API as T-Invest API
    participant DB as SQLite

    SCH->>HM: get_candles(figi, timeframe)
    HM-->>SCH: List[Candle]
    SCH->>ST: check_last_signal(candles)
    ST-->>SCH: Signal | None
    SCH->>DB: has_open_trade_on_timeframe_accounts(...)
    SCH->>ORC: process_signals([signal], ticker, figi, tp%, sl%)
    ORC->>DB: save(LiveTrade PENDING)
    ORC->>PM: calculate_trade_parameters(...)
    PM->>API: get_positions / last prices / instruments
    PM-->>ORC: TradeParameters
    ORC->>TE: execute_trade(params)
    TE->>API: post_market_order
    TE->>API: post_stop_order (TP)
    TE->>API: post_stop_order (SL)
    TE-->>ORC: TradeExecutionResult
    ORC->>API: get_positions (position_id)
    ORC->>DB: save(LiveTrade OPEN)
```

Два независимых пути исполнения:

- **Бэктест**: `strategy.run(candles)` → `detect_signals()` → `TradeSimulator.run()`
  (вход по `open` следующей свечи, TP/SL по `high`/`low`) → `calculate_stats()`.
- **Live**: `check_last_signal()` → `execute_live_trades(orchestrator, ...)` → API.

Правила выхода задаются один раз: `ExitPolicy` (сейчас `PercentExitPolicy` из
`config/tp_sl.json`) в `TradeSimulator`, TP/SL — из конфига стратегии. Критерий входа —
`detect_signals()`; `entry_filter()` остаётся хуком базового класса, но стратегии его не
переопределяют: фильтр, которому нужна цена следующей свечи, live применить не может
(T3-8b, ADR-028). Ряд свечей на оба пути готовит `prepare_candles()`. `allow_short`
соблюдается всеми тремя путями: симуляцией, `check_last_signal()` и `execute_live_trades()`.

Модель исполнения (ADR-012) — пессимистичная там, где OHLC не даёт ответа:

| Ситуация | Правило |
|---|---|
| свеча задела TP и SL | исполняется SL |
| свеча открылась за уровнем SL | выход по `open` (хуже уровня) |
| свеча открылась за уровнем TP | выход по `open` (лучше уровня) |
| время выхода | конец бара (`open_time + bar_duration`) |

Уровни TP/SL строятся от **сырого** `candle.open`; издержки меняют только цену
исполнения, поэтому набор сделок не зависит от модели издержек (ADR-017). Флаг
`levels_from_fill=True` повторяет live-конвенцию (уровни от факта исполнения) и
используется только для чувствительности. `Trade.exit_reason` различает `TP`, `SL`,
`GAP` и `TIME` (позиция открыта на конец периода), `exit_type` — тип заявки.

PnL считается тремя слоями: `pnl_price` (сырые цены) → `pnl_after_market_costs`
(спред и проскальзывание) → `pnl_net` (минус комиссия и маржа). `COMMISSION_MODE`
читается из окружения: `NONE` делает GROSS-прогон действительно gross.

Используются разные модели: `Trade` (симуляция) и `LiveTrade` (реальная торговля),
см. `docs/STRATEGY_CONTRACT.md`.

**Дивиденды** (`src/backtest/dividends.py`, ADR-025). Свечи не корректируются, PnL не
меняется — сделка только помечается:

| Правило | Значение |
|---|---|
| отсечка (ex-бар) | до `dividends.t1_settlement_switch` (2023-07-31) — сессия самого `last_buy_date`, после — следующая сессия; weekend-бары участвуют (ADR-030) |
| пометка | `entry_time < ex_bar_open <= exit_time` (то же окно, что у `gap_affected`) |
| применение события | падение на ex-баре ≥ `gap_match_ratio` (0.3) от `dividend_gross / prev_close`; рост не считается никогда |
| иначе | `no_gap_match`: событие печатается с причиной, сделки не помечаются |
| `status: not_paid` | объявленная, но не выплаченная сумма (GAZP 2022-10-10) — сделок не помечает |
| `future` / `out_of_history` | вычисляются из свечей, в файле не хранятся: экс-дата после последней свечи / до первой |
| слияние выплат | одна экс-дата = одно событие: `dividend_gross` — сумма, `payouts` — разбивка |
| `dividend_net` в API | по факту **gross**: SBER 2024 вернул 33.30 при объявленных 33.30 ₽ |

Набор сделок обязан совпадать с календарём и без него. Отчёт печатает варианты «без
dividend-affected» и «без gap- или dividend-affected» рядом с обычными итогами, плюс
покрытие: тикеры и годы, для которых API не вернул событий (**unconfirmed**, не «нет
выплат»), события `future` / `out_of_history` / `not_paid` отдельными строками и гэпы
>5%, которые календарь не объясняет.

---

## 6. Торговый цикл планировщика

| Задача | Приоритет | Cron | Функция |
|---|---|---|---|
| Обновление данных | P0 CRITICAL | каждую минуту, сек. 5, часы 5–23 и 0 | `update_market_data` |
| Запуск стратегий | P0 CRITICAL | `*/30`, сек. 15, часы 5–23 и 0 | `run_trading_strategies` |
| Сбор стоп-ордеров | P1 IMPORTANT | `*/2` мин | `collect_stop_orders` |
| Мониторинг позиций | P2 BACKGROUND | `*/3` мин | `monitor_open_positions` |

При старте выполняется `_startup_reconcile()` — сначала `PendingRecovery` (зависшие
PENDING), затем сверка стоп-ордеров; закрывает сделки, исполненные пока процесс был
остановлен. `PendingRecovery` вызывается также в P2 перед сверкой: PENDING-записи без
`position_id` не видны ни сверке, ни сборщику ордеров (ADR-013).

**ДЕФЕКТ:** комментарии в коде обещают «05:00–00:30» и «каждые 15 минут», фактически
`hour="5-23,0"` (до 00:59) и `minute="*/3"` (каждые 3 минуты). Источник истины — cron.

Приоритеты реализованы через `threading.Lock`, но `max_instances=1` у APScheduler уже
сериализует задачи; `can_run_task()` проверяет `critical_lock.locked()` без захвата.
Практический эффект приоритетов близок к нулю.

### Режим торговли

`config/trading_mode.py` → `resolve_trading_mode()`:

| `TRADING_MODE` | `LIVE_CONFIRM` | Поведение |
|---|---|---|
| не задан / `dry_run` | — | сигналы находятся и логируются, ордера не отправляются |
| `live` | не `yes` | `TradingModeError` на старте процесса |
| `live` | `yes` | реальные ордера |

`TEST_MODE=true` подменяет рыночные сигналы фиктивными (для проверки процесса).

---

## 7. Хранилища

### PostgreSQL (рыночные данные)

Таблица `market_data` (модель `MarketData` в `src/market_data/history_manager.py`):

| Колонка | Тип | Примечание |
|---|---|---|
| id | BigInteger PK | |
| figi | String(50) | индекс |
| ticker | String(50) | индекс |
| timeframe | String(10) | `30m`/`1h`/`4h`/`1d`/`1w` |
| open_time | DateTime(timezone=True) | **MSK** после `_convert_utc_to_msk` |
| open/high/low/close | Numeric(14,6) | |
| volume | BigInteger | |
| volume_buy / volume_sell | BigInteger NULL | объём по сторонам сделки в лотах, из API (ADR-050); NULL у строк, загруженных до миграции |
| is_complete | Boolean | |
| candle_source | Integer | 0 UNSPECIFIED, 1 EXCHANGE, 2 DEALER_WEEKEND. Фактически в базе у всех 164 306 баров `1`, включая 7885 weekend-баров, поэтому маркер `== 2` для определения выходного бара непригоден (ADR-031); выходной бар определяется `open_time.weekday() >= 5` в MSK |

`UNIQUE (figi, timeframe, open_time)`. Схема создаётся не приложением, а вручную
(`Base.metadata.create_all` закомментирован).

### PostgreSQL (сделки и стоп-ордера)

Основное хранилище для `live_trades` и `stop_orders`: `PgLiveTradeRepository` /
`PgStopOrderRepository` (`src/trading/pg_repository.py`).

Идемпотентность live-сигналов (ADR-010):

| Объект | Назначение |
|---|---|
| `live_trades.signal_key` | `figi\|timeframe\|candle_open_time\|direction`; NULL у старых записей |
| `uq_live_trades_signal_key` | частичный уникальный индекс `WHERE signal_key IS NOT NULL` |

`create_pending_if_absent()` выполняет `INSERT ... ON CONFLICT (signal_key) WHERE
signal_key IS NOT NULL DO NOTHING` **до** отправки ордера. `rowcount = 0` означает, что
сигнал уже обработан (в этом или предыдущем запуске процесса) — ордер не отправляется.

Если процесс упал после вставки PENDING, но до записи OPEN, остаётся сделка без
`position_id`, невидимая сверке. Её разбирает `PendingRecovery` (ADR-013):
`get_stale_pending()` → сверка с портфелем и операциями → OPEN, CANCELLED (с
освобождением ключа) или «нужна ручная проверка» (ключ сохраняется).

Схема: `_ensure_schema()` проверяет наличие колонки и индекса через `information_schema` /
`pg_indexes` (прав владельца не требует) и вызывает DDL только если объект отсутствует.
На рабочей БД владелец таблиц — отдельная роль, поэтому изменение схемы выполняется
заранее: `migrations/migrate_add_signal_key.py` под владельцем.

Подключение: драйвер задаётся явно — `postgresql+psycopg2://` (SQLAlchemy 2.1 по
умолчанию выбирает `psycopg` v3, который не установлен).

### SQLite (сделки, legacy)

Не используется production-кодом (`scheduler.py`, `scheduler_notifier.py` работают через
PostgreSQL). Оставлен для legacy-скриптов и локальных проверок.

`live_trades` — `trade_id` (PK, текст), `position_id`, `strategy_name`, `timeframe`,
`ticker`, `figi`, `direction`, `signal_key` (только PG), `entry_time/price`, `lots`,
`lot_size`, `position_size`, `exit_time/price/type`, `pnl_abs/percent`, `tp_price/sl_price`,
`tp_percent/sl_percent`, `status` (PENDING/OPEN/CLOSED/FAILED/CANCELLED), `account_id`
(Fernet), `account_id_hash`, `orders_collected`, `error_message`, `metadata` (JSON).

`stop_orders` — `stop_order_id`, `position_id`, `trade_id`, `order_type` (TP/SL),
`stop_price`, `status` (ACTIVE/EXECUTED/CANCELLED/EXPIRED), `metadata` (JSON).

Схема создаётся в `LiveTradeRepository._create_table()`, изменения — вручную через
`migrations/*.py`. Alembic не используется.

### Расхождения

- `src/storage/models.py` описывает таблицу `marketdata` (без `figi`, `time` вместо
  `open_time`) — **не используется**, конфликтует с реальной схемой.
- `pg_repository.py` дублирует SQLite-репозитории «один-в-один» по интерфейсу;
  SQLite-версии выведены из production-пути, но ещё не удалены (T2-4).

---

## 8. Безопасность

| Место | Проблема | Уровень |
|---|---|---|
| ~~`src/utils/crypto.py:29-30`~~ | ~~при отсутствии ключа логирует сгенерированный `ACCOUNT_ENCRYPTION_KEY`~~ **Исправлено (T0-2):** ключ больше не генерируется и не логируется, при отсутствии — `ValueError` с командой генерации | — |
| ~~`src/trading/account_selector.py:49-53`~~ | ~~`debug`-лог печатает полный `account_id`~~ **Исправлено (T0-2):** `src/utils/masking.py::mask_account_id` → `***1234`, применено также в `orchestrator`, `position_manager`, `trade_executor`, `account_info` | — |
| ~~`scheduler.py:39`, `scheduler_notifier.py:51,59`~~ | ~~`DRY_RUN = False`, `LIVE_TRADING = True` захардкожены~~ **Исправлено (T4-5):** режим только из `TRADING_MODE` (по умолчанию `dry_run`), `live` требует `LIVE_CONFIRM=yes`; в `dry_run` ордера не отправляются | — |
| `history_manager.py:54-58`, `pg_repository.py:32-37` и др. | пароль PostgreSQL в URL; SQLAlchemy может вывести URL в лог ошибки | высокий |
| `dashboard/app.py:75` | `app.run(debug=True)` — Werkzeug debugger = RCE при внешнем доступе | высокий при публикации |

Правило проекта: секреты только в `.env`, в логи не попадают.

---

## 9. Известные дефекты (проверено по коду)

### Блокирующие запуск

1. ~~`src/strategies/strategy_registry.py:17-27` — 9 импортов несуществующих пакетов.~~
   **Исправлено (T0-1):** в реестре остались `sma_crossover` и
   `dual_ma_crossover_after_testing`, отсутствующие коды перечислены в TODO-комментарии.
   **T3-6 (ADR-014):** ручные импорты убраны совсем — стратегии регистрируются
   декоратором, реестр обнаруживает пакеты лениво; несуществующий пакет в списке
   теперь невозможен.
2. ~~`scheduler.py:33`, `scheduler_notifier.py:45` — импорт отсутствующего
   `src.strategies.dual_ma_crossover`.~~ **Исправлено (T0-3):** оба модуля импортируют
   существующий пакет `dual_ma_crossover_after_testing`. Импорт отсутствующего пакета
   остался только в одноразовых скриптах — см. п. 22a.
3. ~~`scheduler.py:463,512` вызывает `strategy.check_last_signal()`, а `scheduler.py:558` —
   `strategy.execute_live_trades()`; у `dual_ma_crossover_after_testing/strategy.py`
   этих методов **нет**.~~ **Исправлено (T0-3):** методы реализованы в `BaseStrategy`,
   `scheduler.py` и `scheduler_notifier.py` импортируют существующий пакет
   `dual_ma_crossover_after_testing`.
4. ~~Нет `src/__init__.py`, `src/strategies/__init__.py`, `src/backtest/__init__.py`,
   `src/storage/__init__.py`.~~ **Исправлено (T0-5).**

### Логика

5. ~~`scheduler.py:463` и `:512` — `check_last_signal()` вызывается дважды за итерацию.~~
   **Исправлено (T1-4):** сигнал разрешается один раз, внутри ветки (`TEST_MODE` или
   продакшн); тест `tests/test_scheduler_signal_lookup.py` считает вызовы.
6. ~~`base_strategy.py:208,221` — `self.allow_short` присваивается дважды.~~
   **Исправлено (T3-3):** присваивание одно.
7. ~~`base_strategy.py:293-294` — `total_pnl_percent` делится на `initial_balance`, хотя
   `total_pnl` считается по фактическим позициям; при `position_size_percent < 100`
   доходность занижена.~~ **Исправлено (T1-4, ADR-026):** старая метрика оставлена как
   «доходность на капитал счёта», рядом добавлена `total_pnl_percent_engaged` —
   доходность на первоначально задействованный капитал. Дашборд не сломан.
8. ~~`base_strategy.py:382-383` — Sharpe берёт `closed_trades[0]` без сортировки по времени.~~
   **Исправлено (T1-4, ADR-026):** порядок `(exit_time, entry_time)`, окно от самого
   раннего входа до самого позднего выхода, порог 10 сделок.
9. ~~`base_strategy.py:390-406` — Z-score считается по несортированному списку сделок.~~
   **Исправлено (T1-4, ADR-026):** тот же порядок реализации, порог 30 сделок, причина
   в `z_score_reason`.
10. ~~`execute_trades()` в каждой стратегии: `position_size = current_balance`
    (`position_size_percent` игнорируется), одна позиция одновременно, `exit_time`
    равен `candle.open_time` (время выхода некорректно), TP и SL проверяются в одной
    свече без приоритета «что раньше» (всегда TP первым — оптимистично).~~
    **Исправлено (T3-3, T3-5, ADR-011, ADR-012):** цикл вынесен в `TradeSimulator`,
    `position_size_percent` учитывается, при касании обоих уровней исполняется SL,
    гэп исполняется по `open`, `exit_time` — конец бара. Осталось (T3-5d, T2-7):
    одна позиция одновременно, нет проскальзывания внутри бара.
10a. ~~`dual_ma_crossover_after_testing`: фильтр `max_adaptive_deviation_percent`
    применяется только в `execute_trades`, поэтому live может открыть сделку, которую
    бэктест отклоняет.~~ **Частично исправлено (T3-3):** фильтры вынесены в
    `entry_filter()`, который вызывается на свече исполнения — той же, что видит
    бэктест. Остаточное расхождение: live не знает `open` следующей свечи на момент
    сигнала, поэтому `check_last_signal()` фильтр не применяет (T3-4, `EntryPolicy`).
    **Измерено (T3-8, ADR-027):** тест паритета подтверждает дефект — live открывает
    сделку, которую бэктест отклоняет; туда же фильтр свечей `volume > 0` и порог ≥ 51
    бара в live, из-за которых нулевые объёмы сдвигают индикаторы и бар сигнала.
    **Закрыто (T3-8b, ADR-028):** фильтр удалён из бэктеста (на 20 тикерах он режет 45%
    входов и ухудшает выборку: +1.45 против +2.66 bps), подготовка свечей вынесена в
    `src/market_data/preparation.py::prepare_candles()` и вызывается из `BaseStrategy.run()`,
    `BaseStrategy.check_last_signal()` и `scheduler._process_instrument()`; прогрев задаёт
    `BaseStrategy.min_candles`. `model_revision` 3: 929 → 1711 сделок, +2.71 → +2.66 bps,
    оба CI содержат ноль, вердикт `inconclusive`.
10d. ~~TP/SL жили в `DEFAULT_CONFIG` стратегий, а `BaseStrategy` подставлял `1.5 / 1.0`
    при отсутствии ключа. `scheduler.py` создавал стратегию без тикера, поэтому live
    торговал фолбэком для всех инструментов, а не значениями из конфига; сравнить два
    прогона по уровням было нельзя.~~ **Исправлено (T3-4, ADR-019):** `ExitPolicy` +
    `config/tp_sl.json` с `version`/`sha256`, `MissingExitPolicyError` вместо дефолта,
    `tp_sl_version` в отчётах. Покрытие: `dual_ma` 21/44 инструмента на 4h, 0 на 1h/1d
    (остальные пропускаются с `ERROR`); заполнение — T3-4a.
10b. ~~`TradeSimulator._try_entry` строил TP/SL от `entry_price` с издержками, поэтому
    включение спреда/проскальзывания меняло уровни, набор сделок (52 → 53) и «−39%» PnL.
    Метка GROSS при этом не была gross: комиссия и маржа вычитались всегда.~~
    **Исправлено (T2-7a, ADR-017):** уровни от сырого `open`, три слоя PnL, `exit_reason`,
    `COMMISSION_MODE` из env, `scripts/cost_audit.py`. Чистые издержки рынка SBER 4h —
    −6.9% от gross (−1 652.70 ₽); OOS-expectancy bootstrap-CI включает ноль (54 сделки).
10c. ~~`config/commissions.py` начислял маржу на всё тело позиции и минимум за один день
    (`max(1, days)`), поэтому позиция на собственные средства платила за перенос.
    У CRU6 стоял `tick_size = 0.01` вместо 0.001 ₽, тиковые издержки были завышены в 10 раз.~~
    **Исправлено (T2-7a, ADR-018):** плата только на непокрытую часть,
    `margin_nights()` = 0 для внутридневной сделки, `config/costs.json` v2.
    SBER 4h net 16 600.73 ₽ (было 16 724.98 ₽ по неверной модели); CRU6 net 3 475.33 ₽.
    **Тариф приведён к правилам брокера (T2-17, ревизия ADR-018):** таблица 12 диапазонов
    до `inf` (5/40/75/180/350/700/1 750/3 500/6 900 ₽, далее 0.068% / 0.065% / 0.057%
    в сутки), верхняя граница включена, `check_bracket_table()` ловит дыры и обрезание.
    `MARGIN_SHORT_UNCOVERED` и `MARGIN_MIN_UNCOVERED` удалены: шорт — заём бумаг по
    правилу. `MARGIN_MIN_BORROWED = 0.01 ₽` отсекает float-остаток, из-за которого
    покрытая позиция платила 5 ₽. Один расчёт — `calculate_trade_commissions()` для
    `BaseStrategy` и `cost_audit`. Поштучная сверка 1589 сделок 4h — 0 изменений,
    `model_revision` 3.
11. `config/commissions.py:41` — `COMMISSION_MODE = "SHORT_ONLY"` глобально; бэктест
    LONG не учитывает комиссии, сравнение стратегий некорректно.
    **Частично закрыто (T2-7, ADR-016):** спред и проскальзывание теперь учитываются
    (`src/backtest/costs.py`), а отчёт показывает комиссию отдельной строкой и помечает
    нулевую модель как GROSS. **T2-7a (ADR-017):** режим читается из `COMMISSION_MODE`
    (env), `NONE` отключает комиссию полностью; три слоя PnL разделяют цену, издержки
    рынка и комиссию. Глобальный режим по умолчанию (`SHORT_ONLY`) остаётся: перевести
    его в конфиг стратегии — отдельная задача.
12. `config/trading_config.py:13` — `max_positions_per_account = 6`, а
    `docs/PROJECT_DOCUMENTATION.md` и docstring `orchestrator` говорят про 3.
13. Смешаны naive и aware datetime: API отдаёт UTC, `HistoryManager` конвертирует в MSK
    (aware), сделки пишутся `datetime.now()` (naive, локальное время).

### Дублирование и мусор

14. `src/sma_crossover/` ≡ `src/strategies/sma_crossover/` (полная копия).
15. `src/candle_patterns/` vs `src/strategies/candle_patterns/` (вторая отсутствует в копии).
16. `app_dashboard.py` (1794 строки) vs пакет `dashboard/` — два дашборда.
17. `src/strategies/sma_crossover_strategy.py` + `sma_crossover_config.py` — старые версии
    рядом с пакетом.
18. `src/strategies/levels_detector{,_v4,_v5,_debug}.py` — 4 версии одного детектора.
19. ~~`config/config.py` — пустой файл.~~ **Удалён (T0-6).**
20. `src/backtest/backtester.py` — свой `Trade`/`Order`, не связан с `BaseStrategy`.
20a. ~~`optimization/grid_tp_sl_dual_ma.py` подбирает TP/SL на той же истории, на которой
    потом отчитывается, — метрики систематически завышены.~~ **Закрыто (T2-8, ADR-015):**
    `src/backtest/walk_forward.py` + `scripts/walk_forward.py` — отбор параметров на train,
    оценка только на OOS-периодах. Скрипт подбора не удалён, но его результат больше
    не считается доказательством.
21. `scheduler.py` (855) и `scheduler_notifier.py` (1060) — почти полные дубликаты.
22. 20+ одноразовых скриптов в корне (`check_data_db.py`, `inspect_client.py`,
    `export_aflt_candles.py`, `test_*.py`, ...).
22a. Импорт отсутствующего `src.strategies.dual_ma_crossover` в одноразовых скриптах:
    `dry_run_signal_check.py:22`, `dual_ma_signals.py:29`,
    `dual_ma_signals_dashboard_aligned.py:35`, `optimization/grid_tp_sl_dual_ma.py:30`,
    `scripts/export_dual_ma_to_postgres.py:41`, `scripts/export_dual_ma_trades.py:36`.
    Скрипты не запускаются; перевести на `dual_ma_crossover_after_testing` или
    переместить в `archive/` (T1-3).
23. `src/brokers/position_manager.py:271-299` — недостижимый блок после `return`
    (там же `F821: remaining_positions` — имя не определено). Мёртвый код, удалить.

### Инфраструктура

24. ~~Нет `pyproject.toml` / `requirements.txt` / lock-файла — зависимости не
    воспроизводимы.~~ **Исправлено (T0-4):** `pyproject.toml` + `uv.lock` +
    сгенерированный `requirements.txt`, SDK вендорен в `vendor/` (см. ADR-009).
25. Нет CI, `test_*.py` в корне — скрипты с побочными эффектами при импорте (не pytest).
    Каталог `tests/` создан (T0-3), покрытие пока только контракт стратегий.
26. Нет Docker (`Dockerfile`, `docker-compose.yml`, healthcheck).
27. Рабочая копия не является git-репозиторием.
28. `ruff check src` — 134 замечания на момент T0-2 (baseline, не исправлялись):
    `UP045`/`UP006` (typing → PEP 604/585), `I001` (порядок импортов), `F401`, `E722`.
29. `candle_source` не различает выходные бары в **1d и 4h**: у всех 164 306 баров
    этих ТФ значение `1` (`EXCHANGE`), включая 7885 weekend-баров; `2`
    (`DEALER_WEEKEND`) там не встречается ни разу. Поле при загрузке **не
    теряется** — `sdk_broker.get_candles` передаёт `candle.candle_source`,
    `HistoryManager` пишет его в БД и читает обратно, — но запрос не задаёт
    `GetCandlesRequest.candle_source_type` (значение по умолчанию 0, «все свечи»),
    и сервер помечает все бары как биржевые. Поэтому классификация выходных в 4h
    идёт по `open_time.weekday() >= 5` в MSK (ADR-031), а не по этому полю.
    **Поправка (ADR-038):** в **1h** маркер работает — из 1 987 976 баров
    `source = 2` у 378 517, и он стоит не только на выходных, но и на праздниках,
    когда биржа закрыта, а торгует дилер (2025-05-01, 2026-01-07, 2025-12-31,
    2026-01-02). H2a использует `source = 2` как исключение вместо перечисления
    Сб/Вс. Выходные торги в 1h начинаются 2022-05-28, не в марте 2025.
    Отдельная мелкая задача — проверить, меняет ли `candle_source_type=INCLUDE_WEEKEND`
    (3) маркировку в 1d/4h; на модель не влияет.
30. ~~Загрузка истории виснет на мёртвом соединении с PostgreSQL и теряет чанк
    молча.~~ **Исправлено (T2-26, ADR-037):** `HistoryManager` создавал движок без
    `connect_timeout`/keepalive/`statement_timeout` — после того как сервер закрыл
    сокет, psycopg2 ждал его без ограничения (загрузка 1h встала на 20 тикерах и
    514 972 барах, CPU 0, сессии в `pg_stat_activity` нет). `_save_candles_to_db`
    глотал исключение, а `CandleLoader.load_period` глушил ошибку чанка, поэтому
    потерянный чанк печатался как `ok` (ALRS 32 232 бара против ~34 000 у соседей).
    Теперь: таймауты соединения и запроса, одна повторная попытка записи, затем
    исключение; `load_period` поднимает `ChunkLoadError`, `load_range` кладёт его в
    `LoadStats.errors`; `scripts/load_history.py --skip-existing` продолжает
    прерванную загрузку по базе. Заодно исправлен `update_history()` — вызов
    `_save_candles_to_db` без `ticker` (`TypeError` при каждом обновлении).

---

## 10. Целевая архитектура (предложение)

```mermaid
flowchart LR
    subgraph app["Приложение"]
        SCHED[scheduler]
        DASH[dashboard]
        CLI[cli]
    end
    subgraph domain["Домен (чистый Python, без API/БД)"]
        STRAT["strategies/<br/>только detect_signals"]
        EXEC["TradeSimulator<br/>единый TP/SL/комиссии"]
        WF["WalkForward<br/>train → test"]
        RISK["RiskManager<br/>размер позиции"]
        STATS[StatsCalculator]
    end
    subgraph infra["Инфраструктура"]
        BROKER["BrokerPort → TinkoffAdapter"]
        REPO["TradeRepository<br/>→ PostgreSQL"]
        MKT[MarketDataRepository]
    end

    SCHED --> STRAT
    SCHED --> RISK
    SCHED --> EXEC
    DASH --> STRAT
    STRAT --> MKT
    EXEC --> STATS
    WF --> STRAT
    WF --> EXEC
    SCHED --> BROKER
    SCHED --> REPO
```

Ключевые изменения (детали — `docs/DECISIONS.md`):

1. **Тонкий контракт стратегии**: стратегия отдаёт только сигналы. Всё остальное
   (TP/SL, размер позиции, комиссии, MFE/MAE, статистика) — в общем движке.
2. **Один репозиторий сделок** (PostgreSQL) + Alembic.
3. **pydantic-settings** вместо `os.getenv` в 15 местах.
4. Разделение `app/` (запуск), `domain/` (логика), `infra/` (адаптеры).

---

## 11. Как читать этот проект

1. `src/strategies/base_strategy.py` — контракт `Signal`/`Trade` и вся математика PnL.
2. `src/strategies/dual_ma_crossover_after_testing/strategy.py` — эталон «стратегия +
   симуляция в одном файле» (то, что предлагается разделить).
3. `src/trading/orchestrator.py` — путь реального ордера.
4. `scheduler.py` — расписание и сборка компонентов.
5. `docs/STRATEGY_CONTRACT.md` — как писать новую стратегию.
6. `sdk_t_bank_docs/services/` — что именно принимает и возвращает T-Invest API: перед
   любым кодом с API ищем метод и его поля через `codebase_tool`/`grep_search` по этой
   папке (`methods.mdx` — методы и поля, `head-*` — обзор, `faq_*` — ограничения,
   `errors/api_errors.json` — коды ошибок). Поля «по памяти» не придумываются.
