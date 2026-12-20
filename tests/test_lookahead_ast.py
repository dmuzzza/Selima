"""AST look-ahead prefilter: each rule fires on the pattern and stays quiet on honest code."""

from __future__ import annotations

from pathlib import Path

from src.backtest.lookahead_ast import (
    HIGH,
    MEDIUM,
    scan_file,
    scan_package,
    scan_paths,
    scan_source,
)


def rules(source: str) -> list[str]:
    return [item.rule for item in scan_source(source)]


# ── negative shift ────────────────────────────────────────────────────────────


def test_a_negative_shift_is_flagged() -> None:
    findings = scan_source("value = series.shift(-1)\n")
    assert [item.rule for item in findings] == ["negative_shift"]
    assert findings[0].severity == HIGH


def test_a_positive_shift_is_not_flagged() -> None:
    assert rules("value = series.shift(1)\n") == []


def test_a_negative_shift_keyword_is_flagged() -> None:
    assert rules("value = series.shift(periods=-3)\n") == ["negative_shift"]


def test_a_shift_by_a_variable_is_not_flagged() -> None:
    assert rules("value = series.shift(offset)\n") == []


# ── centered window ───────────────────────────────────────────────────────────


def test_a_centered_rolling_window_is_flagged() -> None:
    findings = scan_source("mean = series.rolling(20, center=True).mean()\n")
    assert [item.rule for item in findings] == ["centered_window"]
    assert findings[0].severity == HIGH


def test_a_trailing_rolling_window_is_not_flagged() -> None:
    assert rules("mean = series.rolling(20).mean()\n") == []
    assert rules("mean = series.rolling(20, center=False).mean()\n") == []


# ── future index ──────────────────────────────────────────────────────────────


def test_reading_the_next_bar_is_flagged() -> None:
    source = "for i in range(len(candles)):\n    nxt = candles[i + 1]\n"
    findings = scan_source(source)
    assert [item.rule for item in findings] == ["future_index"]
    assert findings[0].severity == MEDIUM


def test_the_commuted_form_is_flagged() -> None:
    source = "for i in range(len(candles)):\n    nxt = candles[1 + i]\n"
    assert rules(source) == ["future_index"]


def test_the_current_and_previous_bar_are_not_flagged() -> None:
    source = (
        "for i in range(len(candles)):\n"
        "    now = candles[i]\n"
        "    prev = candles[i - 1]\n"
    )
    assert rules(source) == []


def test_a_future_index_with_a_non_index_name_is_not_flagged() -> None:
    assert rules("item = candles[offset + 1]\n") == []


# ── whole-series aggregate ────────────────────────────────────────────────────


def test_max_over_the_whole_series_is_flagged() -> None:
    findings = scan_source("peak = max(candles)\n")
    assert [item.rule for item in findings] == ["whole_series_aggregate"]
    assert findings[0].severity == "low"


def test_max_over_a_window_is_not_flagged() -> None:
    assert rules("peak = max(candles[i - 20 : i])\n") == []
    assert rules("peak = max(candles)\n".replace("max(candles)", "max(window)")) == []


def test_max_over_a_comprehension_of_the_series_is_flagged() -> None:
    assert rules("peak = max(bar.close for bar in candles)\n") == ["whole_series_aggregate"]


# ── files and packages ────────────────────────────────────────────────────────


def test_scan_file_reports_the_path_and_line(tmp_path: Path) -> None:
    file = tmp_path / "strategy.py"
    file.write_text("x = 1\npeak = max(candles)\n", encoding="utf-8")
    findings = scan_file(file)
    assert len(findings) == 1
    assert findings[0].line == 2
    assert findings[0].path == str(file)


def test_a_syntax_error_is_a_finding_not_a_crash(tmp_path: Path) -> None:
    file = tmp_path / "broken.py"
    file.write_text("def broken(:\n", encoding="utf-8")
    findings = scan_file(file)
    assert [item.rule for item in findings] == ["syntax_error"]


def test_scan_paths_walks_directories_and_skips_pycache(tmp_path: Path) -> None:
    (tmp_path / "strategy.py").write_text("x = series.shift(-1)\n", encoding="utf-8")
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "cached.py").write_text("x = series.shift(-1)\n", encoding="utf-8")
    assert len(scan_paths([tmp_path])) == 1


def test_scan_package_covers_the_sibling_modules(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "strategy.py").write_text("x = 1\n", encoding="utf-8")
    (package / "config.py").write_text("y = series.shift(-1)\n", encoding="utf-8")
    findings = scan_package(package / "strategy.py")
    assert [item.rule for item in findings] == ["negative_shift"]


def test_the_level_breakout_package_has_no_high_findings() -> None:
    """The ported strategy must not trip the sure rules."""
    module = Path(__file__).resolve().parents[1] / "src" / "strategies" / "level_breakout"
    findings = scan_package(module / "strategy.py")
    assert [item for item in findings if item.severity == HIGH] == []
