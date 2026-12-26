"""scripts/situation_levels.py: template + payload -> working page."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.situation_levels import (
    PLACEHOLDER,
    TEMPLATE_PATH,
    build,
    load_payload,
    main,
)

PAYLOAD = {"order": {"tickers": ["SBER"]}, "meta": {"visible": 300}, "tickers": {}}


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8", newline="")
    return path


def test_the_template_holds_the_placeholder_and_the_model() -> None:
    page = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert PLACEHOLDER in page
    assert "breakoutTrades" in page, "the JS model must stay in the page"


def test_the_template_is_valid_javascript_on_its_own() -> None:
    """Opened directly the page must say it is a template, not draw an empty chart."""
    page = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "const DATA = " + PLACEHOLDER + ";" in page
    assert "if (!DATA) {" in page
    assert "scripts/situation_levels.py" in page


def test_build_substitutes_the_payload(tmp_path: Path) -> None:
    template = write(tmp_path / "page.html", "<p>const DATA = " + PLACEHOLDER + ";</p>")
    payload = write(tmp_path / "data.json", json.dumps(PAYLOAD))
    page = build(template, payload)
    assert page == "<p>const DATA = " + json.dumps(PAYLOAD) + ";</p>"


def test_a_missing_placeholder_is_an_error(tmp_path: Path) -> None:
    template = write(tmp_path / "page.html", "<p>no placeholder</p>")
    payload = write(tmp_path / "data.json", json.dumps(PAYLOAD))
    with pytest.raises(SystemExit):
        build(template, payload)


def test_invalid_json_is_an_error(tmp_path: Path) -> None:
    payload = write(tmp_path / "data.json", "{not json")
    with pytest.raises(SystemExit):
        load_payload(payload)


def test_a_missing_payload_key_is_an_error(tmp_path: Path) -> None:
    payload = write(tmp_path / "data.json", json.dumps({"order": {}, "meta": {}}))
    with pytest.raises(SystemExit):
        load_payload(payload)


def test_main_writes_the_page(tmp_path: Path) -> None:
    template = write(tmp_path / "page.html", "<p>const DATA = " + PLACEHOLDER + ";</p>")
    payload = write(tmp_path / "data.json", json.dumps(PAYLOAD))
    out = tmp_path / "out" / "page.html"

    code = main(
        ["--no-data", "--template", str(template), "--data", str(payload), "--out", str(out)]
    )

    assert code == 0
    assert out.read_text(encoding="utf-8") == "<p>const DATA = " + json.dumps(PAYLOAD) + ";</p>"
