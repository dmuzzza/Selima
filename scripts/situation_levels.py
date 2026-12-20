"""Build the level-breakout working page from a template and a JSON payload.

    uv run python scripts/situation_levels.py
    uv run python scripts/situation_levels.py --data out/situation_levels_data.json \
        --out out/situation_levels.html

The page (`out/situation_levels.html`) is a template with one placeholder,
`__DATA__`, and a payload (`out/situation_levels_data.json`, git-ignored). The
model itself — levels, signals, trades — still lives in the page's JS
(`breakoutTrades`); this script only stitches the two parts together, so the
page can be rebuilt in a second without a database.

`--data` must be a JSON object with the page's payload shape: `order`, `meta`
and `tickers` (see `out/situation_levels_data.json`).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TEMPLATE_PATH = ROOT / "src" / "visualization" / "situation_levels_template.html"
DATA_PATH = ROOT / "out" / "situation_levels_data.json"
OUT_PATH = ROOT / "out" / "situation_levels.html"

PLACEHOLDER = "/*__DATA__*/ null"
REQUIRED_KEYS = ("order", "meta", "tickers")


def load_payload(path: Path) -> str:
    """Read and validate the payload; returns its exact text for substitution."""
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise SystemExit(f"{path}: invalid JSON — {error}") from error
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: payload must be a JSON object")
    missing = [key for key in REQUIRED_KEYS if key not in data]
    if missing:
        raise SystemExit(f"{path}: missing payload keys: {', '.join(missing)}")
    return text


def build(template: Path, payload: Path) -> str:
    """Template text with the payload substituted into the `__DATA__` placeholder."""
    page = template.read_text(encoding="utf-8")
    if PLACEHOLDER not in page:
        raise SystemExit(f"{template}: placeholder {PLACEHOLDER} not found")
    return page.replace(PLACEHOLDER, load_payload(payload), 1)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build out/situation_levels.html from template + JSON payload."
    )
    parser.add_argument("--template", default=str(TEMPLATE_PATH), help="page template")
    parser.add_argument("--data", default=str(DATA_PATH), help="JSON payload")
    parser.add_argument("--out", default=str(OUT_PATH), help="output HTML page")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    template = Path(args.template)
    payload = Path(args.data)
    out = Path(args.out)

    page = build(template, payload)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", newline="")
    print(
        f"saved {out} ({len(page.encode('utf-8'))} bytes) "
        f"from {template.name} + {payload.name}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
