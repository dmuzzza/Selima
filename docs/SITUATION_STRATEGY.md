# Работа по снимку ситуации и пробойной стратегии

Сводка всего, что связано с рабочей страницей
`out/situation_patterns_macd.html`: файлы, тесты, задачи, ADR и открытые пункты.
Снимок на 2026-12-17.

## 1. Рабочая страница (эксперимент)

| Файл | Что это |
|---|---|
| `out/situation_patterns_macd.html` | **Главный рабочий файл.** Копия `situation_patterns.html`, в которой вручную переделана торговая модель: только уровни, без EMA/MACD/паттернов. Вход по `open` бара после пробойной свечи, SL за уровнем ±10 bps, TP по ТФ (1h 1.5%, 4h 2.5%, 1d 4%), одна позиция на тикер+ТФ (`busyUntil`), SL выигрывает в одной свече, фильтр гэпа 1%, фильтр встречного уровня 0.5% (`COUNTER_LEVEL_PCT`), денежная симуляция (баланс 100 000, нотионал 100 000, комиссия 0.05% за сторону), таблица и итоги. Тикеры: MGNT, T, VTBR, GAZP, AFLT, PLZL; ТФ 1h/4h/1d. |
| `out/situation_patterns.html` | Снимок до экспериментов (с паттернами). |
| `out/situation.html`, `out/situation_nozones.html` | Более ранние снимки (T2-32, T2-36). |

**Важно:** изменения торговой модели (пробойные сделки, TP/SL по ТФ, комиссия, фильтры)
живут **только в `out/situation_patterns_macd.html`** — `out/` в `.gitignore`.
В `src/visualization/situation_template.html` их нет: в репозиторий модель не переносилась.

**2026-12-18:** payload страницы пересобран кодом репозитория с фильтром аномальных
баров (ADR-051) и причинной склейкой (ADR-052) на том же диапазоне дат
(13.09–21.11.2026); JS-модель не тронута, бэкапы — `out/situation_patterns_macd.pre_anomaly.html`
и `out/situation_patterns_macd.pre_causal_merge.html`. MGNT 1h 22.09 06:00,
17.10 19:00, 18.10 19:00 больше не дают уровней; low 1779 распался на две линии
(29.10 → пробой 03.11, 05.11 → пробой 20.11). Сделок 290 → 267, net +92 269 →
+92 090 ₽ (после ADR-051 было 257 / +94 808 ₽).

**2026-12-18 (вечер):** payload пересобран ещё раз — склейка «ценовая полоса, затем
время» и будний `candle_source == 2` (дилерский сеанс праздника) как торговый бар
(ADR-053); бэкап — `out/situation_patterns_macd.pre_band_merge.html`. MGNT 1h low
1759.5 (27.10 09:00) и 1760.5 (03.11 13:00) склеились с касанием 04.11 23:00
(1761.0) в одну живую линию 1760.33; на T/VTBR/AFLT 1h добавилось 1–2 экстремума
04.11. Сделок 267 → 269, net +92 090 → +92 608 ₽ (TP 113 → 114, SL 152 → 153).

## 2. Код в репозитории

| Файл | Роль |
|---|---|
| `scripts/situation.py` | Генератор снимка: свечи из БД, экстремумы, уровни, паттерны, дожи, сделки → один HTML. Флаги `--tickers`, `--tf`, `--bars`, `--merge-pct`, `--merge-span-bars` (ADR-049), `--sl-pad-bps`, `--trade-bars`, `--no-trades` и др. `DEFAULT_TICKERS = MGNT, T, VTBR, SBER, GAZP`. |
| `src/visualization/situation.py` | Экстремумы по телам, уровни, пробои (`break_pct` 0.1/0.3/0.5%), склейка уровней ±0.4% и `max_span_bars=150` (`group_levels`, `merge_levels`), `build_slice`; уровни строятся без выходных и плоских аукционных баров, будний `candle_source == 2` (дилерский сеанс) — торговый (`is_anomalous_bar`, `trading_candles`, ADR-051, ADR-053); склейка: сначала ценовая полоса (`_band_span`), внутри — по времени, пробой между точками рвёт группу (`_group_time_ordered`, ADR-052, ADR-053). |
| `src/visualization/situation_template.html` | Шаблон самодостаточной страницы (Canvas + vanilla JS). |
| `src/visualization/swings.py` | Экстремумы по телам (пивоты, ZigZag-порог) — ADR-041. |
| `src/visualization/patterns.py` | Свечные паттерны по ТЗ `out/candlestick_patterns_detection.md` — ADR-045. |
| `src/visualization/doji.py` | Дожи среди экстремумов — ADR-044. |
| `src/visualization/zones.py` | Зоны консолидации — ADR-043 (слой отключён в T2-36). |
| `src/visualization/trade_plan.py` | Тестовые TP/SL по паттернам, `walk_exit()` — ADR-047, ADR-048. |
| `src/visualization/adaptive_ma.py` | EMA 100/200, `ema()`, адаптивная MA — ADR-040. |
| `src/visualization/pattern_audit.py` | Аудит паттернов: матрицы, инверсия, R-экскурсии, сетка выходов, шум, тайминг — ADR-048. |
| `src/visualization/pattern_audit_report.py` | HTML-отчёт аудита — ADR-048. |
| `scripts/pattern_audit.py` | CLI аудита (`--trials`, `--extension`, `--min-trades`, `--html`). |
| `config/instruments.json` | Тикеры и FIGI (источник списка для `situation.py`). |

### Объём по сторонам сделки (T2-39 / T2-40)

| Файл | Роль |
|---|---|
| `src/market_data/models.py` | `Candle.volume_buy` / `volume_sell` (`int \| None`). |
| `src/brokers/sdk_broker.py` | Чтение разбивки из `HistoricCandle`, `_split_volumes()`: `0/0` при `volume > 0` → `None`. |
| `src/market_data/history_manager.py` | Колонки `volume_buy` / `volume_sell` в `MarketData`, чтение, UPSERT. |
| `migrations/migrate_add_volume_buy_sell.py` | Идемпотентная миграция PostgreSQL. |

## 3. Тесты

| Файл | Что покрывает |
|---|---|
| `tests/test_situation.py` | Уровни, пробои, склейка (`max_span_bars`). |
| `tests/test_swings.py` | Экстремумы по телам. |
| `tests/test_patterns.py` | Свечные паттерны, неторговые бары. |
| `tests/test_doji.py` | Дожи. |
| `tests/test_zones.py` | Зоны консолидации. |
| `tests/test_trade_plan.py` | `plan_trades()`, `walk_exit()`, `summarize_trades()`. |
| `tests/test_adaptive_ma.py` | EMA, адаптивная MA. |
| `tests/test_pattern_audit.py` | Аудит паттернов (29 тестов). |
| `tests/test_pattern_audit_report.py` | HTML-отчёт аудита (10 тестов). |
| `tests/test_volume_split.py` | `volume_buy` / `volume_sell`: модель, SDK, запись, `0/0 → None` (9 тестов). |

## 4. Документация

- `docs/DECISIONS.md`: ADR-041 … ADR-053.
  - ADR-041 экстремумы по телам; ADR-042 снимок ситуации; ADR-043 зоны;
    ADR-044 дожи; ADR-045 паттерны; ADR-046 зоны выключены и умолчания;
    ADR-047 тестовые TP/SL; ADR-048 аудит паттернов;
    ADR-049 склейка уровней по времени; ADR-050 `volume_buy` / `volume_sell`
    (включая «Догрузка 2026-12-17: что осталось»); ADR-051 аномальные бары
    (выходные и плоские) не строят уровни; ADR-052 причинная склейка уровней
    (пробой между точками рвёт группу); ADR-053 склейка «полоса → время» и
    будний `candle_source == 2` — торговый бар.
- `docs/TASKS.md`: T2-29, T2-30, T2-31, T2-32, T2-33, T2-34, T2-36, T2-37,
  T2-38, T2-39, T2-41, T2-42, T2-43 (done), **T2-40 (todo)**.
- `docs/CHANGELOG.md`: записи по T2-32…T2-39.
- `docs/ARCHITECTURE.md`: §3 (`src/visualization/*`, `scripts/situation.py`),
  §7 (таблица `market_data`, колонки `volume_buy` / `volume_sell`).
- `README.md`: команды `scripts/situation.py`, `scripts/pattern_audit.py`,
  миграция `migrate_add_volume_buy_sell.py`.

## 5. Коммиты

| Коммит | Сообщение |
|---|---|
| `35be315` | `feat(visualization): pattern trade audit with inversion, noise floor, exit timing and HTML report (T2-38)` |
| `81f897c` | `fix(visualization): limit level merging by time span to stop phantom lines (T2-38)` |
| `ba994af` | `feat(market_data): store volume_buy and volume_sell split in candles (T2-39)` |
| `23ef660` | `docs: update changelog, ADR-049/050, architecture, README and TASKS (T2-38, T2-39)` |

Не закоммичено на 2026-12-17: `src/brokers/sdk_broker.py` (`_split_volumes`),
`tests/test_volume_split.py` (+3 теста), `docs/{CHANGELOG,DECISIONS,TASKS}.md`
(запись T2-40).

## 6. Открытые пункты

1. **T2-40 (бэклог).** Хвост догрузки разбивки объёма:
   - `get_all_candles` в SDK теряет по одному бару на стыке окон (1h — час каждые
     7 дней, 4h — 4 часа, 1d — день в год; ~5 924 / 396 / 87 баров);
   - 8 тикеров загружены частично: NVTK, OGKB, NLMK, MTSS, NMTP, MVID, MTLRP, NKHP.
2. **Правило пробоя (MGNT 1d 11.11.2024).** Уровень закрыт 20.12.2024 на +0.09%, а
   `break_pct = 0.5%` даёт решающий пробой только 25.12 и вход 26.12. По всем срезам
   таких задержек 92 из 487 (18.9%). Решение не принято: оставить / первое закрытие /
   снизить порог.
3. **Экспериментальная модель не перенесена в репозиторий.** `breakoutTrades`,
   `TP_BY_TF`, комиссия, `GAP_MAX_PCT`, `COUNTER_LEVEL_PCT` есть только в
   `out/situation_patterns_macd.html`; шаблон `situation_template.html` их не знает.
4. **Проверка in-sample.** Все цифры пробойной модели (290 сделок, win 41.1%,
   +92 269 ₽ с фильтром встречного уровня) — на той же истории; walk-forward не
   делался.
5. **PLZL 4h** — в базе 0 свечей.
6. **Расширение на 20 тикеров** — отложено.
