"""Self-contained HTML dashboard for the split-take report (ADR-060).

No CDN, no external assets: the payload is embedded as JSON and the page draws
its own SVG charts with plain DOM code. Open the file directly in a browser.
"""

from __future__ import annotations

import json
from typing import Any

TEMPLATE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Сплит-тейк: результаты</title>
<style>
  :root {
    --bg: #0d1017;
    --panel: #151a23;
    --panel-2: #1b2130;
    --line: #252c3a;
    --text: #e6e9ef;
    --muted: #8b95a7;
    --up: #2f9e6b;
    --down: #d94b53;
    --accent: #6aa9ff;
    --warn: #d8a657;
    --radius: 10px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 13px/1.45 -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
    padding: 0 0 60px;
  }
  .wrap { max-width: 1500px; margin: 0 auto; padding: 0 18px; }
  header {
    padding: 18px 0 12px; border-bottom: 1px solid var(--line); margin-bottom: 18px;
  }
  h1 { font-size: 19px; margin: 0 0 6px; font-weight: 600; }
  h2 { font-size: 15px; margin: 26px 0 10px; font-weight: 600; }
  h3 { font-size: 13px; margin: 16px 0 8px; font-weight: 600; color: var(--muted); }
  .meta { color: var(--muted); font-size: 12px; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; }
  .card {
    background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius);
    padding: 12px 14px;
  }
  .card .label { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }
  .card .value { font-size: 22px; font-weight: 600; margin-top: 4px; }
  .card .sub { color: var(--muted); font-size: 12px; margin-top: 2px; }
  .pos { color: var(--up); }
  .neg { color: var(--down); }
  table { border-collapse: collapse; width: 100%; font-size: 12px; }
  th, td { padding: 6px 8px; text-align: right; border-bottom: 1px solid var(--line); white-space: nowrap; }
  th:first-child, td:first-child { text-align: left; }
  th { color: var(--muted); font-weight: 500; position: sticky; top: 0; background: var(--panel-2); }
  tbody tr:hover { background: var(--panel-2); }
  .table-box {
    background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius);
    max-height: 460px; overflow: auto;
  }
  .panel {
    background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius);
    padding: 12px 14px;
  }
  .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  @media (max-width: 1100px) { .grid-2 { grid-template-columns: 1fr; } }
  select {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--line);
    border-radius: 6px; padding: 4px 8px; font: inherit;
  }
  .row { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; }
  svg { display: block; width: 100%; height: 240px; }
  .bar-up { fill: var(--up); }
  .bar-down { fill: var(--down); }
  .axis { stroke: var(--line); stroke-width: 1; }
  .zero { stroke: var(--muted); stroke-width: 1; stroke-dasharray: 3 3; }
  .tick { fill: var(--muted); font-size: 10px; }
  .equity { fill: none; stroke: var(--accent); stroke-width: 1.6; }
  .pill {
    display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 11px;
    border: 1px solid var(--line); background: var(--panel-2);
  }
  .ok { color: var(--up); }
  .bad { color: var(--down); }
  .note { color: var(--muted); font-size: 12px; margin: 6px 0 0; }
  .flag { color: var(--warn); }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Сплит-тейк (ADR-058) против одного тейка · level_breakout</h1>
    <div class="meta" id="meta"></div>
  </header>

  <h2>Сводка</h2>
  <div class="cards" id="cards"></div>

  <h2>Сравнение вариантов</h2>
  <div class="table-box"><table id="variants"></table></div>
  <p class="note">split — три равные части и перенос стопа (ADR-058); single — один тейк на полном TP, тот же вход и тот же уровень стопа. Комиссии и спред/проскальзывание включены.</p>

  <h2>Помесячный результат</h2>
  <div class="row">
    <label class="meta">Вариант:
      <select id="variant">
        <option value="split">split</option>
        <option value="single">single</option>
      </select>
    </label>
    <span class="meta" id="monthly-note"></span>
  </div>
  <div class="panel"><svg id="monthly"></svg></div>
  <div class="table-box" style="margin-top:10px"><table id="months"></table></div>

  <h2>По годам</h2>
  <div class="table-box"><table id="years"></table></div>

  <h2>Кривая капитала</h2>
  <div class="panel"><svg id="equity"></svg></div>

  <h2>Тикеры</h2>
  <div class="table-box"><table id="tickers"></table></div>
  <p class="note" id="ticker-note"></p>

  <h2>Вопрос 1: занижает ли какой-то ТФ вин рейт</h2>
  <div class="table-box"><table id="timeframes"></table></div>
  <div class="table-box" style="margin-top:10px"><table id="matrix"></table></div>
  <p class="note" id="tf-note"></p>

  <h2>Три слоя PnL</h2>
  <div class="table-box"><table id="layers"></table></div>
  <p class="note">price — по сырым ценам; after costs — после спреда и проскальзывания; net — после комиссий. Разница между слоями — это то, что съедает издержки.</p>

  <h2>Вопрос 2: признаки loss-сделок против прибыльных</h2>
  <div class="table-box"><table id="features"></table></div>
  <p class="note">Все признаки известны на баре входа (причинно). z — насколько различие значимо: |z| &gt; 2 читается как различие, а не шум. lift &gt; 1 значит признак чаще/больше у убыточных.</p>

  <h2>Признак → результат (квантили)</h2>
  <div class="table-box"><table id="buckets"></table></div>
  <p class="note">Сделки разбиты на 4 равные группы по значению признака на входе. Если у группы с лучшим признаком net заметно выше, признак можно использовать как фильтр.</p>

  <h2>Как закрывались позиции</h2>
  <div class="grid-2">
    <div class="table-box"><table id="exits"></table></div>
    <div class="table-box"><table id="takes"></table></div>
  </div>

  <h2>Дни недели и часы входа</h2>
  <div class="grid-2">
    <div class="table-box"><table id="weekdays"></table></div>
    <div class="table-box"><table id="hours"></table></div>
  </div>

  <h2>Аудит причинности</h2>
  <div class="table-box"><table id="audit"></table></div>
  <p class="note" id="audit-note"></p>

  <h2>Лучшие и худшие сделки</h2>
  <div class="grid-2">
    <div class="table-box"><table id="best"></table></div>
    <div class="table-box"><table id="worst"></table></div>
  </div>
</div>

<script id="payload" type="application/json">__PAYLOAD__</script>
<script>
const DATA = JSON.parse(document.getElementById("payload").textContent);
const el = (id) => document.getElementById(id);

function money(value) {
  const sign = value > 0 ? "+" : "";
  return sign + Math.round(value).toLocaleString("ru-RU") + " ₽";
}
function num(value, digits = 1) {
  return Number(value).toLocaleString("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function signed(value, digits = 1) {
  return (value > 0 ? "+" : "") + num(value, digits);
}
function cls(value) { return value > 0 ? "pos" : value < 0 ? "neg" : ""; }

function table(target, columns, rows) {
  const head = "<thead><tr>" + columns.map((c) => `<th>${c.title}</th>`).join("") + "</tr></thead>";
  const body = "<tbody>" + rows.map((row) =>
    "<tr>" + columns.map((c) => `<td class="${c.cls ? c.cls(row) : ""}">${c.get(row)}</td>`).join("") + "</tr>"
  ).join("") + "</tbody>";
  el(target).innerHTML = head + body;
}

function svgBar(target, rows, valueKey, labelKey) {
  const svg = el(target);
  const width = 1000, height = 240, pad = { l: 52, r: 10, t: 10, b: 26 };
  const values = rows.map((row) => row[valueKey]);
  const max = Math.max(0, ...values), min = Math.min(0, ...values);
  const span = (max - min) || 1;
  const innerW = width - pad.l - pad.r, innerH = height - pad.t - pad.b;
  const y = (value) => pad.t + (max - value) / span * innerH;
  const step = innerW / Math.max(rows.length, 1);
  const barW = Math.max(1.5, step * 0.78);
  let out = `<line class="axis" x1="${pad.l}" y1="${pad.t}" x2="${pad.l}" y2="${height - pad.b}"/>`;
  out += `<line class="zero" x1="${pad.l}" y1="${y(0)}" x2="${width - pad.r}" y2="${y(0)}"/>`;
  out += `<text class="tick" x="4" y="${y(max) + 4}">${Math.round(max)}</text>`;
  out += `<text class="tick" x="4" y="${y(min) + 4}">${Math.round(min)}</text>`;
  rows.forEach((row, index) => {
    const value = row[valueKey];
    const top = Math.min(y(value), y(0));
    const h = Math.max(1, Math.abs(y(value) - y(0)));
    const x = pad.l + index * step + (step - barW) / 2;
    out += `<rect class="${value >= 0 ? "bar-up" : "bar-down"}" x="${x.toFixed(1)}" y="${top.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}"><title>${row[labelKey]}: ${money(value)}</title></rect>`;
    if (index % Math.ceil(rows.length / 14) === 0) {
      out += `<text class="tick" x="${(x + barW / 2).toFixed(1)}" y="${height - 8}" text-anchor="middle">${String(row[labelKey]).slice(2)}</text>`;
    }
  });
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("preserveAspectRatio", "none");
  svg.innerHTML = out;
}

function svgLine(target, points) {
  const svg = el(target);
  const width = 1000, height = 240, pad = { l: 52, r: 10, t: 10, b: 26 };
  if (!points.length) { svg.innerHTML = ""; return; }
  const values = points.map((point) => point.net);
  const max = Math.max(0, ...values), min = Math.min(0, ...values);
  const span = (max - min) || 1;
  const innerW = width - pad.l - pad.r, innerH = height - pad.t - pad.b;
  const x = (index) => pad.l + index / Math.max(points.length - 1, 1) * innerW;
  const y = (value) => pad.t + (max - value) / span * innerH;
  const path = points.map((point, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${y(point.net).toFixed(1)}`).join(" ");
  let out = `<line class="axis" x1="${pad.l}" y1="${pad.t}" x2="${pad.l}" y2="${height - pad.b}"/>`;
  out += `<line class="zero" x1="${pad.l}" y1="${y(0)}" x2="${width - pad.r}" y2="${y(0)}"/>`;
  out += `<text class="tick" x="4" y="${y(max) + 4}">${Math.round(max)}</text>`;
  out += `<text class="tick" x="4" y="${y(min) + 4}">${Math.round(min)}</text>`;
  out += `<path class="equity" d="${path}"/>`;
  out += `<text class="tick" x="${pad.l}" y="${height - 8}">${points[0].date}</text>`;
  out += `<text class="tick" x="${width - pad.r}" y="${height - 8}" text-anchor="end">${points[points.length - 1].date}</text>`;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("preserveAspectRatio", "none");
  svg.innerHTML = out;
}

function summaryCard(title, summary) {
  return `<div class="card">
    <div class="label">${title}</div>
    <div class="value ${cls(summary.net)}">${money(summary.net)}</div>
    <div class="sub">${summary.trades} сделок · win ${num(summary.win_rate)}% · PF ${num(summary.profit_factor, 2)}</div>
    <div class="sub">expectancy ${money(summary.expectancy)} · DD ${money(summary.max_drawdown)}</div>
  </div>`;
}

function renderMeta() {
  const meta = DATA.meta;
  const done = meta.slices.filter((slice) => !slice.skipped);
  const first = done.map((slice) => slice.first).sort()[0];
  const last = done.map((slice) => slice.last).sort().slice(-1)[0];
  el("meta").textContent =
    `${meta.tickers.length} тикеров · ТФ ${meta.timeframes.join(", ")} · ${first} — ${last} · ` +
    `комиссии ${meta.commission_mode} · costs: ${meta.costs}`;
}

function renderCards() {
  const split = DATA.variants.split.summary;
  const single = DATA.variants.single.summary;
  const deltaNet = split.net - single.net;
  const deltaWin = split.win_rate - single.win_rate;
  const splitCosts = split.gross - split.net;
  const singleCosts = single.gross - single.net;
  el("cards").innerHTML =
    summaryCard("split", split) + summaryCard("single", single) +
    `<div class="card">
      <div class="label">Разница (split − single)</div>
      <div class="value ${cls(deltaNet)}">${money(deltaNet)}</div>
      <div class="sub">win ${signed(deltaWin)} п.п. · PF ${signed(split.profit_factor - single.profit_factor, 2)}</div>
      <div class="sub">тейки split: ${split.takes.join(" / ")}</div>
    </div>` +
    `<div class="card">
      <div class="label">Издержки (gross − net)</div>
      <div class="value neg">${money(splitCosts)}</div>
      <div class="sub">single: ${money(singleCosts)}</div>
      <div class="sub">gross split ${money(split.gross)} · single ${money(single.gross)}</div>
    </div>` +
    `<div class="card">
      <div class="label">Просадка</div>
      <div class="value">${money(split.max_drawdown)}</div>
      <div class="sub">single: ${money(single.max_drawdown)}</div>
      <div class="sub">avg win ${money(split.avg_win)} · avg loss ${money(split.avg_loss)}</div>
    </div>`;
}

function renderYears(variant) {
  table("years", [
    { title: "год", get: (row) => row.year },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate) },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
    { title: "PF", get: (row) => num(row.profit_factor, 2) },
    { title: "expectancy", get: (row) => money(row.expectancy), cls: (row) => cls(row.expectancy) },
    { title: "max DD", get: (row) => money(row.max_drawdown), cls: () => "neg" },
  ], DATA.variants[variant].by_year || []);
}

function renderVariants() {
  const rows = ["split", "single"].map((name) => ({ name, ...DATA.variants[name].summary }));
  table("variants", [
    { title: "вариант", get: (row) => row.name },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate), cls: (row) => (row.win_rate >= 50 ? "pos" : "") },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
    { title: "gross", get: (row) => money(row.gross), cls: (row) => cls(row.gross) },
    { title: "PF", get: (row) => num(row.profit_factor, 2) },
    { title: "expectancy", get: (row) => money(row.expectancy), cls: (row) => cls(row.expectancy) },
    { title: "avg win", get: (row) => money(row.avg_win) },
    { title: "avg loss", get: (row) => money(row.avg_loss) },
    { title: "max DD", get: (row) => money(row.max_drawdown), cls: () => "neg" },
    { title: "TP1/TP2/TP3", get: (row) => row.takes.join(" / ") },
  ], rows);
}

function renderMonthly(variant) {
  const months = DATA.variants[variant].by_month;
  svgBar("monthly", months, "net", "month");
  const positive = months.filter((month) => month.net > 0).length;
  el("monthly-note").textContent =
    `${months.length} месяцев · плюсовых ${positive} (${num(positive / Math.max(months.length, 1) * 100)}%)`;
  table("months", [
    { title: "месяц", get: (row) => row.month },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate) },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
  ], months);
}

function renderTickers(variant) {
  const rows = DATA.variants[variant].by_ticker;
  table("tickers", [
    { title: "тикер", get: (row) => row.ticker },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate), cls: (row) => (row.win_rate >= 50 ? "pos" : "neg") },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
    { title: "PF", get: (row) => num(row.profit_factor, 2) },
    { title: "expectancy", get: (row) => money(row.expectancy), cls: (row) => cls(row.expectancy) },
    { title: "max DD", get: (row) => money(row.max_drawdown), cls: () => "neg" },
    { title: "TP1/2/3", get: (row) => row.takes.join("/") },
  ], rows);
  const best = rows.slice(0, 3).map((row) => `${row.ticker} ${money(row.net)}`).join(", ");
  const worst = rows.slice(-3).map((row) => `${row.ticker} ${money(row.net)}`).join(", ");
  el("ticker-note").textContent = `Лучшие: ${best}. Худшие: ${worst}.`;
}

function renderTimeframes() {
  const split = DATA.variants.split;
  table("timeframes", [
    { title: "ТФ", get: (row) => row.timeframe },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate), cls: (row) => (row.win_rate >= 50 ? "pos" : "neg") },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
    { title: "PF", get: (row) => num(row.profit_factor, 2) },
    { title: "expectancy", get: (row) => money(row.expectancy), cls: (row) => cls(row.expectancy) },
    { title: "avg win", get: (row) => money(row.avg_win) },
    { title: "avg loss", get: (row) => money(row.avg_loss) },
  ], split.by_timeframe);

  const byCell = {};
  split.by_ticker_timeframe.forEach((row) => {
    byCell[`${row.ticker}|${row.timeframe}`] = row;
  });
  const timeframes = split.by_timeframe.map((row) => row.timeframe);
  table("matrix", [
    { title: "тикер", get: (row) => row.ticker },
    ...timeframes.map((timeframe) => ({
      title: timeframe + " · net / win %",
      get: (row) => {
        const cell = byCell[`${row.ticker}|${timeframe}`];
        return cell ? `${money(cell.net)} / ${num(cell.win_rate)}%` : "—";
      },
      cls: (row) => {
        const cell = byCell[`${row.ticker}|${timeframe}`];
        return cell ? cls(cell.net) : "";
      },
    })),
  ], split.by_ticker);

  const parts = split.by_timeframe.map((row) => `${row.timeframe}: win ${num(row.win_rate)}% при ${row.trades} сделках`);
  el("tf-note").textContent =
    `${parts.join(" · ")}. Общий win rate — средневзвешенный по ТФ: если один ТФ торгует чаще и хуже, он тянет общий вниз.`;
}

function renderFeatures() {
  table("features", [
    { title: "признак", get: (row) => row.name },
    { title: "вид", get: (row) => row.kind },
    { title: "win", get: (row) => num(row.win, 3) },
    { title: "loss", get: (row) => num(row.loss, 3) },
    { title: "lift", get: (row) => num(row.lift, 2), cls: (row) => (row.lift > 1.15 ? "flag" : "") },
    { title: "z", get: (row) => signed(row.z, 2), cls: (row) => (Math.abs(row.z) >= 2 ? "flag" : "") },
  ], DATA.variants.split.features);
}

function renderLayers(variant) {
  const split = DATA.variants[variant].summary;
  const single = DATA.variants.single.summary;
  const rows = [
    { name: "price (сырые цены)", split: split.price, single: single.price },
    { name: "after market costs", split: split.gross, single: single.gross },
    { name: "net (после комиссий)", split: split.net, single: single.net },
    { name: "издержки рынка", split: split.gross - split.price, single: single.gross - single.price },
    { name: "комиссии", split: split.net - split.gross, single: single.net - single.gross },
  ];
  table("layers", [
    { title: "слой", get: (row) => row.name },
    { title: variant, get: (row) => money(row.split), cls: (row) => cls(row.split) },
    { title: "single", get: (row) => money(row.single), cls: (row) => cls(row.single) },
  ], rows);
}

function renderBuckets(variant) {
  const groups = DATA.variants[variant].buckets || [];
  const rows = [];
  groups.forEach((group) => {
    group.rows.forEach((row, index) => {
      rows.push({ field: index === 0 ? group.field : "", label: row.label, ...row });
    });
  });
  table("buckets", [
    { title: "признак", get: (row) => row.field },
    { title: "диапазон", get: (row) => row.label },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate) },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
    { title: "PF", get: (row) => num(row.profit_factor, 2) },
    { title: "expectancy", get: (row) => money(row.expectancy), cls: (row) => cls(row.expectancy) },
  ], rows);
}

function renderExits() {
  table("exits", [
    { title: "выход", get: (row) => row.kind },
    { title: "сделок", get: (row) => row.trades },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
  ], DATA.variants.split.exit_breakdown);
  table("takes", [
    { title: "тейков взято", get: (row) => row.takes },
    { title: "сделок", get: (row) => row.trades },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
  ], DATA.variants.split.takes_breakdown);
}

function renderCalendar() {
  const names = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"];
  table("weekdays", [
    { title: "день", get: (row) => names[row.weekday] || row.weekday },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate) },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
  ], DATA.variants.split.by_weekday);
  table("hours", [
    { title: "час входа", get: (row) => String(row.hour).padStart(2, "0") },
    { title: "сделок", get: (row) => row.trades },
    { title: "win %", get: (row) => num(row.win_rate) },
    { title: "net", get: (row) => money(row.net), cls: (row) => cls(row.net) },
  ], DATA.variants.split.by_hour);
}

function renderAudit() {
  const rows = DATA.audit || [];
  table("audit", [
    { title: "тикер", get: (row) => row.ticker },
    { title: "ТФ", get: (row) => row.timeframe },
    { title: "баров", get: (row) => row.bars },
    { title: "сигналов", get: (row) => row.signals },
    { title: "сделок", get: (row) => row.trades },
    { title: "префиксов", get: (row) => row.prefixes },
    { title: "итог", get: (row) => (row.clean ? "clean" : "VIOLATIONS"), cls: (row) => (row.clean ? "ok" : "bad") },
  ], rows);
  const clean = rows.filter((row) => row.clean).length;
  el("audit-note").textContent =
    `${clean}/${rows.length} срезов clean. Проверка: префикс-инвариант сигналов (${DATA.meta.audit_prefixes} префиксов на срез) и причинность исполнения.`;
}

function renderExtremes() {
  const columns = [
    { title: "тикер", get: (row) => row.ticker },
    { title: "ТФ", get: (row) => row.timeframe },
    { title: "вход", get: (row) => row.entry },
    { title: "напр.", get: (row) => row.direction },
    { title: "pnl", get: (row) => money(row.pnl), cls: (row) => cls(row.pnl) },
    { title: "тейков", get: (row) => row.takes },
    { title: "выход", get: (row) => row.stop_kind },
  ];
  table("best", columns, DATA.variants.split.best_trades);
  table("worst", columns, DATA.variants.split.worst_trades);
}

function render() {
  renderMeta();
  renderCards();
  renderVariants();
  renderTimeframes();
  renderFeatures();
  renderExits();
  renderCalendar();
  renderAudit();
  renderExtremes();
  const variant = el("variant").value;
  renderMonthly(variant);
  renderTickers(variant);
  renderYears(variant);
  renderLayers(variant);
  renderBuckets(variant);
  svgLine("equity", DATA.variants[variant].equity);
}

el("variant").addEventListener("change", () => {
  const variant = el("variant").value;
  renderMonthly(variant);
  renderTickers(variant);
  renderYears(variant);
  renderLayers(variant);
  renderBuckets(variant);
  svgLine("equity", DATA.variants[variant].equity);
});

render();
</script>
</body>
</html>
"""


def render_dashboard(payload: dict[str, Any]) -> str:
    """Fill the template with the report payload."""
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return TEMPLATE.replace("__PAYLOAD__", data)
