"""Self-contained HTML page for the pattern audit (ADR-048).

The Markdown report is precise but slow to read: 18 sections of numbers. This
module turns the same payload into one page a human can scan in ten seconds:
the findings on top, the noise band drawn against the real win rate, and every
matrix as bars with a colour-coded expectancy.

No CDN, no network, no framework: one string, inline CSS and a little vanilla
JS for the direction tabs and the column sort. Screening only — the page says
so in the header, because nothing here is a verdict (ADR-023).
"""

from __future__ import annotations

from html import escape
from typing import Any

#: Columns of the condition and formation matrices, in display order.
MATRIX_COLUMNS = (
    "Условие",
    "n",
    "SL / TP",
    "открыто",
    "win",
    "средний %",
    "E[R]",
)

STYLE = """
:root {
  --bg: #0d1117;
  --panel: #161b22;
  --panel-2: #1c2430;
  --line: #263041;
  --text: #e6edf3;
  --muted: #8b949e;
  --sl: #f85149;
  --tp: #2ea043;
  --open: #6e7681;
  --accent: #58a6ff;
  --warn: #d29922;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 28px 32px 64px;
  background: var(--bg);
  color: var(--text);
  font: 14px/1.5 "Segoe UI", system-ui, -apple-system, sans-serif;
}
h1 { font-size: 22px; margin: 0 0 6px; font-weight: 600; }
h2 { font-size: 16px; margin: 32px 0 10px; font-weight: 600; }
h3 { font-size: 13px; margin: 18px 0 8px; color: var(--muted); text-transform: uppercase;
     letter-spacing: .08em; font-weight: 600; }
.meta { color: var(--muted); font-size: 13px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 0; }
.chip { background: var(--panel-2); border: 1px solid var(--line); border-radius: 999px;
        padding: 2px 10px; font-size: 12px; color: var(--muted); }
.chip b { color: var(--text); font-weight: 600; }
.note { margin: 14px 0 0; padding: 10px 14px; border-left: 3px solid var(--warn);
        background: var(--panel); color: var(--muted); font-size: 13px; border-radius: 0 6px 6px 0; }
.tabs { display: flex; gap: 6px; margin: 22px 0 0; }
.tab { background: var(--panel); border: 1px solid var(--line); color: var(--muted);
       padding: 7px 18px; border-radius: 8px; cursor: pointer; font-size: 14px; }
.tab.active { background: var(--accent); border-color: var(--accent); color: #04101f; font-weight: 600; }
.panel { display: none; }
.panel.active { display: block; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px;
        margin: 18px 0 0; }
.kpi { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
.kpi .label { color: var(--muted); font-size: 12px; }
.kpi .value { font-size: 24px; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; }
.kpi .hint { color: var(--muted); font-size: 12px; margin-top: 2px; }
.pos { color: var(--tp); }
.neg { color: var(--sl); }
.findings { margin: 18px 0 0; padding: 0; list-style: none; }
.findings li { background: var(--panel); border: 1px solid var(--line); border-radius: 8px;
               padding: 10px 14px; margin-bottom: 8px; }
.findings b { color: var(--accent); font-weight: 600; }
.noise { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
         padding: 16px 18px; margin-top: 10px; }
.noise-track { position: relative; height: 26px; background: var(--panel-2); border-radius: 6px;
               margin: 26px 0 8px; }
.noise-band { position: absolute; top: 0; bottom: 0; background: rgba(88,166,255,.22);
              border-left: 1px solid rgba(88,166,255,.5); border-right: 1px solid rgba(88,166,255,.5); }
.noise-median { position: absolute; top: -4px; bottom: -4px; width: 2px; background: var(--accent); }
.noise-real { position: absolute; top: -6px; bottom: -6px; width: 3px; background: var(--warn); }
.noise-legend { display: flex; gap: 18px; color: var(--muted); font-size: 12px; flex-wrap: wrap; }
.noise-legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px; }
table { border-collapse: collapse; width: 100%; background: var(--panel);
        border: 1px solid var(--line); border-radius: 10px; overflow: hidden; font-size: 13px; }
th { text-align: left; padding: 8px 10px; background: var(--panel-2); color: var(--muted);
     font-weight: 600; font-size: 12px; white-space: nowrap; cursor: pointer; user-select: none; }
th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; }
td { padding: 6px 10px; border-top: 1px solid var(--line); }
tr:hover td { background: rgba(88,166,255,.05); }
td.small { color: var(--muted); }
.split { display: flex; width: 92px; height: 8px; border-radius: 4px; overflow: hidden;
         background: var(--panel-2); }
.split span { display: block; height: 100%; }
.split .sl { background: var(--sl); }
.split .tp { background: var(--tp); }
.split .op { background: var(--open); }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; }
.card { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
.card .label { color: var(--muted); font-size: 12px; }
.card .value { font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; }
.grid-cell { border-radius: 4px; padding: 4px 6px; text-align: center; font-variant-numeric: tabular-nums; }
.timing-row { display: grid; grid-template-columns: 150px 1fr 60px; gap: 10px; align-items: center;
              margin: 6px 0; }
.timing-row .name { color: var(--muted); font-size: 13px; }
.timing-track { height: 10px; background: var(--panel-2); border-radius: 5px; overflow: hidden; }
.timing-track span { display: block; height: 100%; background: var(--sl); }
.timing-track.tp span { background: var(--tp); }
.timing-row .num { text-align: right; font-variant-numeric: tabular-nums; font-size: 13px; }
footer { margin-top: 40px; color: var(--muted); font-size: 12px; }
"""

SCRIPT = """
document.querySelectorAll('.tab').forEach(function (tab) {
  tab.addEventListener('click', function () {
    document.querySelectorAll('.tab').forEach(function (t) { t.classList.remove('active'); });
    document.querySelectorAll('.panel').forEach(function (p) { p.classList.remove('active'); });
    tab.classList.add('active');
    var panel = document.getElementById(tab.dataset.panel);
    if (panel) { panel.classList.add('active'); }
  });
});

document.querySelectorAll('table').forEach(function (table) {
  table.querySelectorAll('th').forEach(function (th, index) {
    th.addEventListener('click', function () {
      var body = table.tBodies[0];
      var rows = Array.prototype.slice.call(body.rows);
      var ascending = th.dataset.order !== 'asc';
      rows.sort(function (left, right) {
        var a = left.cells[index].dataset.v;
        var b = right.cells[index].dataset.v;
        if (a === undefined || b === undefined) { return 0; }
        var na = parseFloat(a);
        var nb = parseFloat(b);
        if (isNaN(na) || isNaN(nb)) { return String(a).localeCompare(String(b)); }
        return ascending ? na - nb : nb - na;
      });
      rows.forEach(function (row) { body.appendChild(row); });
      table.querySelectorAll('th').forEach(function (other) { delete other.dataset.order; });
      th.dataset.order = ascending ? 'asc' : 'desc';
    });
  });
});
"""


def _pct(value: Any, digits: int = 0) -> str:
    """A share as a percent string; a missing value reads as a dash."""
    if value is None:
        return "—"
    return f"{float(value) * 100:.{digits}f}%"


def _num(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{float(value):+.{digits}f}"


def _sign_class(value: Any) -> str:
    if value is None:
        return ""
    return "pos" if float(value) > 0 else ("neg" if float(value) < 0 else "")


def _split_bar(sl_share: Any, tp_share: Any, open_share: Any) -> str:
    """A stacked bar: stop, target and the share left open."""
    sl = max(0.0, float(sl_share or 0.0))
    tp = max(0.0, float(tp_share or 0.0))
    op = max(0.0, float(open_share or 0.0))
    total = sl + tp + op
    if total <= 0:
        return '<div class="split"></div>'
    return (
        '<div class="split" title="SL '
        f'{_pct(sl_share)} · TP {_pct(tp_share)} · открыто {_pct(open_share)}">'
        f'<span class="sl" style="width:{sl / total * 100:.1f}%"></span>'
        f'<span class="tp" style="width:{tp / total * 100:.1f}%"></span>'
        f'<span class="op" style="width:{op / total * 100:.1f}%"></span>'
        "</div>"
    )


def _kpi(label: str, value: str, hint: str = "", cls: str = "") -> str:
    hint_html = f'<div class="hint">{escape(hint)}</div>' if hint else ""
    return (
        f'<div class="kpi"><div class="label">{escape(label)}</div>'
        f'<div class="value {cls}">{value}</div>{hint_html}</div>'
    )


def _total_row(rows: list[dict[str, Any]]) -> dict[str, Any]:
    for row in rows:
        if row.get("label") == "все сделки":
            return row
    return rows[0] if rows else {}


def _best_worst(rows: list[dict[str, Any]], min_trades: int) -> tuple[dict | None, dict | None]:
    """The strongest and the weakest condition that clears the sample floor.

    Rows about the stop distance are skipped: they describe the geometry the
    trade was given, not a filter an entry could use.
    """
    candidates = [
        row
        for row in rows
        if row.get("label") != "все сделки"
        and not str(row.get("label", "")).startswith("SL ")
        and int(row.get("trades", 0)) >= min_trades
        and row.get("expectancy") is not None
    ]
    if not candidates:
        return None, None
    ordered = sorted(candidates, key=lambda row: float(row["expectancy"]))
    return ordered[-1], ordered[0]


def _findings(direction: dict[str, Any], min_trades: int) -> list[str]:
    """The sentences that answer "why so many stops" from the payload itself."""
    rows = direction.get("rows") or []
    total = _total_row(rows)
    baseline = direction.get("baseline") or {}
    timing = direction.get("timing") or {}
    grid = direction.get("grid") or []
    inversion = direction.get("inversion") or []
    out: list[str] = []

    win = total.get("win_all_share")
    low, high, median = baseline.get("win_p10"), baseline.get("win_p90"), baseline.get("win_median")
    if win is not None and low is not None and high is not None:
        if float(low) <= float(win) <= float(high):
            verdict = "внутри полосы шума — преимущества нет"
        elif float(win) > float(high):
            gap = (float(win) - float(high)) * 100
            verdict = (
                f"выше полосы на {gap:.1f} п.п. — на границе, нужен больший набор"
                if gap < 2.0
                else f"выше полосы на {gap:.1f} п.п."
            )
        else:
            verdict = "ниже полосы шума — хуже случайного входа"
        out.append(
            f"<b>Паттерны против шума.</b> win {_pct(win)} против случайного входа "
            f"{_pct(median)} (полоса {_pct(low)}–{_pct(high)}): {verdict}."
        )

    sl_1 = timing.get("sl_within_1")
    sl_3 = timing.get("sl_within_3")
    if sl_1 is not None:
        out.append(
            f"<b>Момент входа.</b> {_pct(sl_1)} стопов срабатывают на следующем баре, "
            f"{_pct(sl_3)} — в первые три; медиана до SL {timing.get('sl_median_bars', '—')} "
            f"бара против {timing.get('tp_median_bars', '—')} до TP. Цена идёт против входа "
            "сразу, а не после шума."
        )

    best, worst = _best_worst(rows, min_trades)
    if best is not None and worst is not None:
        best_exp = float(best["expectancy"])
        if best_exp <= 0:
            headline = "ни одно условие не выводит сделку в плюс; наименее плохое"
        else:
            headline = "лучшее условие"
        out.append(
            f"<b>Что разделяет сделки.</b> {headline} — «{escape(str(best['label']))}» "
            f"(n={best['trades']}, E[R] {_num(best['expectancy'])}), худшее — "
            f"«{escape(str(worst['label']))}» (n={worst['trades']}, "
            f"E[R] {_num(worst['expectancy'])})."
        )

    strong = [
        row
        for row in inversion
        if int(row.get("trades", 0)) >= min_trades
        and row.get("exp_mirror") is not None
        and row.get("exp_as_is") is not None
    ]
    if strong:
        flipped = max(strong, key=lambda row: float(row["exp_mirror"]) - float(row["exp_as_is"]))
        if float(flipped["exp_mirror"]) > float(flipped["exp_as_is"]):
            out.append(
                f"<b>Перевёрнутый сигнал.</b> «{escape(str(flipped['label']))}» зеркально даёт "
                f"win {_pct(flipped['win_mirror'])} и E[R] {_num(flipped['exp_mirror'])} "
                f"против {_pct(flipped['win_as_is'])} и {_num(flipped['exp_as_is'])} как есть."
            )

    cells = [cell for cell in grid if cell.get("mean_pct") is not None]
    if cells:
        # Compare in R among cells that have a target: a cell without one has no
        # ceiling, so its R is not comparable with the rest.
        scaled = [
            cell
            for cell in cells
            if cell.get("mean_r") is not None and cell.get("tp") is not None
        ]
        if scaled:
            best_cell = max(scaled, key=lambda cell: float(cell["mean_r"]))
            stop = best_cell.get("sl")
            target = best_cell.get("tp")
            stop_text = f"{float(stop):g} ATR" if stop else "без стопа"
            out.append(
                f"<b>Лучшая ячейка сетки.</b> {stop_text} · TP {float(target):g}R: win "
                f"{_pct(best_cell['win_share'])}, средний {_num(best_cell['mean_pct'])}% "
                f"на сделку (E[R] {_num(best_cell['mean_r'])})."
            )
        naked = next(
            (cell for cell in cells if cell.get("sl") is None and cell.get("tp") is None), None
        )
        if naked is not None:
            out.append(
                f"<b>Без стопа и без цели.</b> Только 30 баров удержания: win "
                f"{_pct(naked['win_share'])}, средний {_num(naked['mean_pct'])}% — "
                "направленного преимущества у входа почти нет."
            )
    return out
    return out


def _matrix_table(rows: list[dict[str, Any]]) -> str:
    head = "".join(
        f'<th class="{"num" if index else ""}">{escape(name)}</th>'
        for index, name in enumerate(MATRIX_COLUMNS)
    )
    body: list[str] = []
    for row in rows:
        small = bool(row.get("small"))
        mark = "*" if small else ""
        body.append(
            "<tr>"
            f'<td class="{"small" if small else ""}" data-v="{escape(str(row.get("label", "")))}">'
            f'{escape(str(row.get("label", "")))}{mark}</td>'
            f'<td class="num" data-v="{int(row.get("trades", 0))}">{int(row.get("trades", 0))}</td>'
            f'<td data-v="{float(row.get("expectancy") or 0.0):.3f}">'
            f'{_split_bar(row.get("sl_share"), row.get("tp_share"), row.get("open_share"))}</td>'
            f'<td class="num" data-v="{float(row.get("open_share") or 0.0):.3f}">'
            f'{_pct(row.get("open_share"))}</td>'
            f'<td class="num" data-v="{float(row.get("win_all_share") or 0.0):.3f}">'
            f'{_pct(row.get("win_all_share"))}</td>'
            f'<td class="num {_sign_class(row.get("mean_pct"))}" '
            f'data-v="{float(row.get("mean_pct") or 0.0):.3f}">{_num(row.get("mean_pct"))}</td>'
            f'<td class="num {_sign_class(row.get("expectancy"))}" '
            f'data-v="{float(row.get("expectancy") or 0.0):.3f}">'
            f'{_num(row.get("expectancy"))}</td>'
            "</tr>"
        )
    return (
        '<table><thead><tr>' + head + "</tr></thead><tbody>" + "".join(body) + "</tbody></table>"
    )


def _inversion_table(rows: list[dict[str, Any]]) -> str:
    head = (
        '<tr><th>Формация</th><th class="num">n</th>'
        '<th class="num">win как есть</th><th class="num">win зеркало</th>'
        '<th class="num">E[R] как есть</th><th class="num">E[R] зеркало</th>'
        '<th class="num">Δ E[R]</th></tr>'
    )
    body: list[str] = []
    for row in rows:
        small = bool(row.get("small"))
        mark = "*" if small else ""
        delta = float(row.get("exp_mirror") or 0.0) - float(row.get("exp_as_is") or 0.0)
        body.append(
            "<tr>"
            f'<td class="{"small" if small else ""}" data-v="{escape(str(row.get("label", "")))}">'
            f'{escape(str(row.get("label", "")))}{mark}</td>'
            f'<td class="num" data-v="{int(row.get("trades", 0))}">{int(row.get("trades", 0))}</td>'
            f'<td class="num" data-v="{float(row.get("win_as_is") or 0.0):.3f}">'
            f'{_pct(row.get("win_as_is"))}</td>'
            f'<td class="num" data-v="{float(row.get("win_mirror") or 0.0):.3f}">'
            f'{_pct(row.get("win_mirror"))}</td>'
            f'<td class="num {_sign_class(row.get("exp_as_is"))}" '
            f'data-v="{float(row.get("exp_as_is") or 0.0):.3f}">{_num(row.get("exp_as_is"))}</td>'
            f'<td class="num {_sign_class(row.get("exp_mirror"))}" '
            f'data-v="{float(row.get("exp_mirror") or 0.0):.3f}">{_num(row.get("exp_mirror"))}</td>'
            f'<td class="num {_sign_class(delta)}" data-v="{delta:.3f}">{_num(delta)}</td>'
            "</tr>"
        )
    return "<table><thead>" + head + "</thead><tbody>" + "".join(body) + "</tbody></table>"


def _noise_block(baseline: dict[str, Any], total: dict[str, Any]) -> str:
    win = float(total.get("win_all_share") or 0.0)
    low = float(baseline.get("win_p10") or 0.0)
    high = float(baseline.get("win_p90") or 0.0)
    median = float(baseline.get("win_median") or 0.0)
    mean_real = float(total.get("mean_pct") or 0.0)
    mean_noise = float(baseline.get("mean_pct_median") or 0.0)
    band_left = min(max(low, 0.0), 1.0) * 100
    band_width = max(0.0, min(high, 1.0) - max(low, 0.0)) * 100
    real_left = min(max(win, 0.0), 1.0) * 100
    return (
        '<div class="noise">'
        '<div class="noise-track">'
        f'<div class="noise-band" style="left:{band_left:.1f}%;width:{band_width:.1f}%"></div>'
        f'<div class="noise-median" style="left:{median * 100:.1f}%"></div>'
        f'<div class="noise-real" style="left:{real_left:.1f}%" title="реальные сделки"></div>'
        "</div>"
        '<div class="noise-legend">'
        f'<span><i style="background:var(--warn)"></i>реальные сделки {_pct(win)}</span>'
        f'<span><i style="background:var(--accent)"></i>медиана случайного входа '
        f"{_pct(median)}</span>"
        f'<span><i style="background:rgba(88,166,255,.35)"></i>полоса p10–p90 '
        f"{_pct(low)}–{_pct(high)}</span>"
        f'<span>средний результат: реальный {_num(mean_real)}% · случайный '
        f"{_num(mean_noise)}%</span>"
        f'<span>повторов: {int(baseline.get("trials") or 0)} × '
        f'{int(baseline.get("trades_per_trial") or 0)} сделок</span>'
        "</div></div>"
    )


def _excursion_block(excursion: dict[str, Any]) -> str:
    trades = int(excursion.get("trades") or 0)
    if not trades:
        return '<p class="meta">Экскурсий нет.</p>'
    reached_1 = int(excursion.get("reached_1r_first") or 0)
    reached_2 = int(excursion.get("reached_2r_first") or 0)
    return (
        '<div class="cards">'
        '<div class="card"><div class="label">дошли до +1R раньше −1R</div>'
        f'<div class="value">{_pct(reached_1 / trades)}</div>'
        f'<div class="label">{reached_1} из {trades}</div></div>'
        '<div class="card"><div class="label">дошли до +2R раньше −1R</div>'
        f'<div class="value">{_pct(reached_2 / trades)}</div>'
        f'<div class="label">{reached_2} из {trades}</div></div>'
        '<div class="card"><div class="label">MFE в R</div>'
        f'<div class="value">{excursion.get("mfe_median", "—")}</div>'
        f'<div class="label">p25 {excursion.get("mfe_p25", "—")} · p75 '
        f'{excursion.get("mfe_p75", "—")} · p90 {excursion.get("mfe_p90", "—")}</div></div>'
        '<div class="card"><div class="label">MAE в R</div>'
        f'<div class="value">{excursion.get("mae_median", "—")}</div>'
        f'<div class="label">p25 {excursion.get("mae_p25", "—")} · p75 '
        f'{excursion.get("mae_p75", "—")} · p90 {excursion.get("mae_p90", "—")}</div></div>'
        "</div>"
    )


def _grid_table(grid: list[dict[str, Any]]) -> str:
    if not grid:
        return '<p class="meta">Сетка пуста.</p>'
    stops: list[Any] = []
    targets: list[Any] = []
    for cell in grid:
        if cell.get("sl") not in stops:
            stops.append(cell.get("sl"))
        if cell.get("tp") not in targets:
            targets.append(cell.get("tp"))
    stops.sort(key=lambda value: (value is None, value or 0.0))
    targets.sort(key=lambda value: (value is None, value or 0.0))
    by_key = {(cell.get("sl"), cell.get("tp")): cell for cell in grid}
    scale = max((abs(float(cell["mean_pct"])) for cell in grid if cell.get("mean_pct")), default=1.0)
    head = "<tr><th>Стоп</th>" + "".join(
        f'<th class="num">{("TP " + format(float(target), "g") + "R") if target else "без TP"}</th>'
        for target in targets
    ) + "</tr>"
    body: list[str] = []
    for stop in stops:
        cells: list[str] = []
        for target in targets:
            found = by_key.get((stop, target))
            if found is None:
                cells.append('<td class="num">—</td>')
                continue
            mean_pct = float(found.get("mean_pct") or 0.0)
            alpha = min(1.0, abs(mean_pct) / scale) * 0.55
            colour = "46,160,67" if mean_pct > 0 else "248,81,73"
            cells.append(
                f'<td class="num" data-v="{mean_pct:.3f}">'
                f'<div class="grid-cell" style="background:rgba({colour},{alpha:.2f})">'
                f'{_pct(found.get("win_share"))} · {_num(mean_pct)}%</div></td>'
            )
        label = f"{float(stop):g} ATR" if stop else "без стопа"
        body.append(f"<tr><td>{label}</td>" + "".join(cells) + "</tr>")
    return "<table><thead>" + head + "</thead><tbody>" + "".join(body) + "</tbody></table>"


def _timing_block(timing: dict[str, Any]) -> str:
    if not timing:
        return '<p class="meta">Тайминга нет.</p>'
    rows = (
        ("SL на следующем баре", timing.get("sl_within_1"), "sl"),
        ("SL в первые 3 бара", timing.get("sl_within_3"), "sl"),
        ("SL в первые 5 баров", timing.get("sl_within_5"), "sl"),
        ("TP в первые 5 баров", timing.get("tp_within_5"), "tp"),
        ("TP в первые 10 баров", timing.get("tp_within_10"), "tp"),
    )
    out: list[str] = [
        f'<p class="meta">Медиана: до SL {timing.get("sl_median_bars", "—")} бара · '
        f'до TP {timing.get("tp_median_bars", "—")} бара · закрыто '
        f'TP {timing.get("tp", 0)}, SL {timing.get("sl", 0)}, открыто '
        f'{timing.get("open", 0)}.</p>'
    ]
    for name, value, kind in rows:
        share = float(value or 0.0)
        out.append(
            '<div class="timing-row">'
            f'<div class="name">{name}</div>'
            f'<div class="timing-track {kind}"><span style="width:{share * 100:.1f}%"></span></div>'
            f'<div class="num">{_pct(share)}</div>'
            "</div>"
        )
    return "".join(out)


def _fate_block(fate: dict[str, Any], trade_bars: int, extension: int) -> str:
    trades = int(fate.get("trades") or 0)
    if not trades:
        return '<p class="meta">Незакрытых сделок нет.</p>'
    return (
        '<div class="cards">'
        f'<div class="card"><div class="label">не закрыто за {trade_bars} баров</div>'
        f'<div class="value">{trades}</div></div>'
        f'<div class="card"><div class="label">закрылось бы за {extension}</div>'
        f'<div class="value">{int(fate.get("extended") or 0)}</div>'
        f'<div class="label">TP {fate.get("tp", 0)} · SL {fate.get("sl", 0)} · '
        f'осталось {fate.get("still_open", 0)}</div></div>'
        '<div class="card"><div class="label">средний результат этих сделок</div>'
        f'<div class="value {_sign_class(fate.get("mean_pct"))}">'
        f'{_num(fate.get("mean_pct"))}%</div></div>'
        "</div>"
    )


def _direction_section(
    key: str,
    title: str,
    data: dict[str, Any],
    payload: dict[str, Any],
    min_trades: int,
) -> str:
    rows = data.get("rows") or []
    patterns = data.get("patterns") or []
    total = _total_row(rows)
    timing = data.get("timing") or {}
    baseline = data.get("baseline") or {}
    trade_bars = int(payload.get("trade_bars") or 30)
    kpis = "".join(
        (
            _kpi("SL от закрытых", _pct(total.get("sl_share")), "стоп побеждает в одной свече"),
            _kpi("TP от закрытых", _pct(total.get("tp_share")), ""),
            _kpi("win по всем сделкам", _pct(total.get("win_all_share")), "включая незакрытые"),
            _kpi(
                "E[R] по закрытым",
                _num(total.get("expectancy")),
                "",
                _sign_class(total.get("expectancy")),
            ),
            _kpi(
                "средний результат",
                f"{_num(total.get('mean_pct'))}%",
                "издержки не моделируются",
                _sign_class(total.get("mean_pct")),
            ),
            _kpi("стоп на 1-м баре", _pct(timing.get("sl_within_1")), "вход сразу против"),
        )
    )
    findings = "".join(f"<li>{line}</li>" for line in _findings(data, min_trades))
    return (
        f'<div class="panel{" active" if key == "bull" else ""}" id="panel-{key}">'
        f'<h2>{escape(title)} — {int(data.get("trades") or 0)} сделок</h2>'
        f'<div class="kpis">{kpis}</div>'
        f'<h3>Что видно сразу</h3><ul class="findings">{findings}</ul>'
        '<h3>Паттерны против случайного входа (пол шума)</h3>'
        f"{_noise_block(baseline, total)}"
        f"<h3>Матрица по индикаторам</h3>{_matrix_table(rows)}"
        f"<h3>Матрица по формациям</h3>{_matrix_table(patterns)}"
        "<h3>Инверсия: те же сигналы в другую сторону</h3>"
        f"{_inversion_table(data.get('inversion') or [])}"
        f'<h3>Экскурсии в R (окно {trade_bars} баров)</h3>'
        f"{_excursion_block(data.get('excursion') or {})}"
        "<h3>Сетка выходов: win rate · средний % на сделку</h3>"
        f"{_grid_table(data.get('grid') or [])}"
        f"<h3>Тайминг выходов</h3>{_timing_block(timing)}"
        f"<h3>Сделки, не закрытые за {trade_bars} баров</h3>"
        f"{_fate_block(data.get('open_fate') or {}, trade_bars, 60)}"
        "</div>"
    )


def render_report(payload: dict[str, Any], *, min_trades: int = 30) -> str:
    """The whole page as one self-contained HTML string."""
    directions = payload.get("directions") or {}
    tickers = ", ".join(str(item) for item in payload.get("tickers") or [])
    timeframes = ", ".join(str(item) for item in payload.get("timeframes") or [])
    chips = "".join(
        f'<span class="chip">{escape(name)}: <b>{escape(str(value))}</b></span>'
        for name, value in (
            ("тикеры", tickers),
            ("ТФ", timeframes),
            ("баров на срез", payload.get("bars")),
            ("лимит показа", f'{payload.get("trade_bars")} баров'),
            ("запас стопа", f'{payload.get("sl_pad_bps")} bps'),
            ("порог строки", min_trades),
        )
    )
    if not directions:
        body = '<p class="note">Данных нет: сначала запустите аудит.</p>'
    else:
        body = (
            '<div class="tabs">'
            '<button class="tab active" data-panel="panel-bull">Лонги</button>'
            '<button class="tab" data-panel="panel-bear">Шорты</button>'
            "</div>"
            + _direction_section("bull", "Лонги", directions.get("bull") or {}, payload, min_trades)
            + _direction_section("bear", "Шорты", directions.get("bear") or {}, payload, min_trades)
        )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Аудит паттернов: почему так много стопов</title>"
        f"<style>{STYLE}</style></head><body>"
        "<h1>Аудит паттернов: почему так много стопов</h1>"
        '<div class="meta">Screening, не вердикт (ADR-048). Издержки не моделируются; '
        "найденный фильтр — новая гипотеза со слотом журнала (ADR-029).</div>"
        f'<div class="chips">{chips}</div>'
        '<div class="note">Строки с <b>*</b> — меньше порога '
        f"{min_trades} сделок (ADR-031): читать как намёк, а не результат. "
        "Клик по заголовку колонки сортирует таблицу.</div>"
        f"{body}"
        "<footer>ADR-047 — уровни TP/SL, ADR-048 — измерения. "
        "Отчёт собран из out/pattern_audit.json.</footer>"
        f"<script>{SCRIPT}</script></body></html>"
    )
