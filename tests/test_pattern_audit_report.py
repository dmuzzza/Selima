"""HTML report of the pattern audit (ADR-048)."""

from __future__ import annotations

import pytest

from src.visualization.pattern_audit_report import render_report


def row(
    label: str = "все сделки",
    *,
    trades: int = 100,
    sl_share: float = 0.75,
    tp_share: float = 0.25,
    open_share: float = 0.2,
    win_all_share: float = 0.36,
    mean_pct: float = -0.24,
    expectancy: float = -0.07,
    small: bool = False,
) -> dict:
    return {
        "label": label,
        "trades": trades,
        "closed": 78,
        "stopped": 58,
        "taken": 20,
        "unfinished": 22,
        "sl_share": sl_share,
        "tp_share": tp_share,
        "open_share": open_share,
        "win_all_share": win_all_share,
        "mean_pct": mean_pct,
        "expectancy": expectancy,
        "small": small,
    }


def direction() -> dict:
    return {
        "trades": 100,
        "rows": [
            row(),
            row(
                "цена ниже EMA 200",
                trades=190,
                sl_share=0.81,
                win_all_share=0.29,
                expectancy=-0.24,
            ),
            row("объём < среднего за 30", trades=85, win_all_share=0.32, expectancy=-0.08),
            row("редкое условие", trades=5, expectancy=1.0, small=True),
        ],
        "patterns": [row("hammer", trades=73, expectancy=0.03)],
        "inversion": [
            {
                "label": "inverted_hammer",
                "trades": 57,
                "win_as_is": 0.23,
                "win_mirror": 0.49,
                "exp_as_is": -0.09,
                "exp_mirror": 0.77,
                "small": False,
            },
            {
                "label": "rare",
                "trades": 2,
                "win_as_is": 0.5,
                "win_mirror": 0.5,
                "exp_as_is": 0.0,
                "exp_mirror": 0.0,
                "small": True,
            },
        ],
        "excursion": {
            "trades": 409,
            "reached_1r_first": 183,
            "reached_2r_first": 123,
            "mfe_p25": 0.56,
            "mfe_median": 1.62,
            "mfe_p75": 3.45,
            "mfe_p90": 6.6,
            "mae_p25": 0.59,
            "mae_median": 1.4,
            "mae_p75": 3.28,
            "mae_p90": 8.95,
        },
        "timing": {
            "tp": 80,
            "sl": 240,
            "open": 90,
            "max_bars": 30,
            "tp_median_bars": 8.5,
            "sl_median_bars": 4.0,
            "sl_within_1": 0.3,
            "sl_within_3": 0.44,
            "sl_within_5": 0.56,
            "tp_within_5": 0.35,
            "tp_within_10": 0.6,
        },
        "baseline": {
            "trials": 200,
            "trades_per_trial": 410,
            "win_median": 0.35,
            "win_p10": 0.32,
            "win_p90": 0.38,
            "mean_pct_median": -0.02,
            "mean_pct_p10": -0.3,
            "mean_pct_p90": 0.2,
        },
        "grid": [
            {
                "sl": 1.0,
                "tp": 2.0,
                "trades": 100,
                "win_share": 0.35,
                "mean_pct": 0.18,
                "mean_r": 0.1,
            },
            {
                "sl": 1.0,
                "tp": None,
                "trades": 100,
                "win_share": 0.25,
                "mean_pct": 0.55,
                "mean_r": 0.3,
            },
            {
                "sl": None,
                "tp": None,
                "trades": 100,
                "win_share": 0.51,
                "mean_pct": 0.04,
                "mean_r": None,
            },
        ],
        "open_fate": {
            "trades": 90,
            "extended": 41,
            "tp": 16,
            "sl": 25,
            "still_open": 49,
            "mean_pct": 3.13,
        },
    }


def payload() -> dict:
    return {
        "tickers": ["MGNT", "SBER"],
        "timeframes": ["1h", "4h"],
        "bars": 1300,
        "sl_pad_bps": 10.0,
        "trade_bars": 30,
        "trials": 200,
        "directions": {"bull": direction(), "bear": direction()},
    }


def test_report_is_one_self_contained_document():
    html = render_report(payload())
    assert html.startswith("<!DOCTYPE html>")
    assert html.rstrip().endswith("</html>")
    # No CDN and no external request: the page must open offline.
    assert "http://" not in html
    assert "https://" not in html
    assert "<script src" not in html
    assert "<link" not in html


def test_report_has_both_directions_and_the_noise_block():
    html = render_report(payload())
    assert 'id="panel-bull"' in html
    assert 'id="panel-bear"' in html
    assert "Лонги" in html and "Шорты" in html
    assert "пол шума" in html.lower()
    assert "полоса p10–p90" in html
    assert "Screening, не вердикт" in html


def test_report_renders_the_findings_from_the_payload():
    html = render_report(payload())
    # Win rate sits inside the noise band, so the verdict says so.
    assert "внутри полосы шума" in html
    # The weakest condition above the floor is named.
    assert "цена ниже EMA 200" in html
    # The mirrored formation with the largest gain is named.
    assert "inverted_hammer" in html
    # The best grid cell is described in words.
    assert "без TP" in html


def test_findings_skip_stop_distance_rows_and_rank_the_grid_in_r():
    data = payload()
    data["directions"]["bull"]["rows"] = [
        row(),
        row("SL 0.5–1.0 ATR", trades=39, expectancy=0.9),
        row("объём < среднего за 30", trades=85, expectancy=-0.08),
        row("цена выше EMA 100", trades=150, expectancy=0.05),
    ]
    data["directions"]["bull"]["grid"] = [
        # No target: the mean percent is the highest but the cell is not in R.
        {"sl": 0.5, "tp": None, "trades": 100, "win_share": 0.16, "mean_pct": 0.65, "mean_r": None},
        {"sl": 3.0, "tp": 3.0, "trades": 100, "win_share": 0.45, "mean_pct": 0.38, "mean_r": 0.9},
        {"sl": None, "tp": None, "trades": 100, "win_share": 0.51, "mean_pct": 0.04, "mean_r": None},
    ]
    html = render_report(data)
    assert "SL 0.5–1.0 ATR" not in html.split("Что разделяет сделки")[1].split("</li>")[0]
    assert "3 ATR · TP 3R" in html
    assert "Без стопа и без цели" in html


def test_report_marks_rows_below_the_floor():
    html = render_report(payload(), min_trades=30)
    assert "редкое условие*" in html
    assert "rare*" in html


def test_report_escapes_labels():
    data = payload()
    data["directions"]["bull"]["rows"][1]["label"] = "<script>alert(1)</script>"
    html = render_report(data)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_report_handles_an_empty_payload():
    html = render_report({})
    assert "<!DOCTYPE html>" in html
    assert "Данных нет" in html


def test_report_survives_a_direction_without_data():
    data = payload()
    data["directions"]["bear"] = {}
    html = render_report(data)
    assert 'id="panel-bear"' in html
    assert "Экскурсий нет" in html
    assert "Сетка пуста" in html


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_noise_band_stays_inside_the_track(value: float):
    data = payload()
    data["directions"]["bull"]["baseline"]["win_p10"] = value
    data["directions"]["bull"]["baseline"]["win_p90"] = value
    html = render_report(data)
    assert f"left:{value * 100:.1f}%" in html
