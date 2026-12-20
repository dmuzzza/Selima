"""Static look-ahead prefilter: cheap AST scan of a strategy's source code.

It is a *prefilter*, not a proof: it cannot see the semantics of an index and
will both miss clever peeking and flag honest loops that read `i + 1` for the
right reason. Its job is to point a human at the few lines worth a second look
before the (expensive) runtime audit in `src/backtest/causality.py` runs.

Rules
-----
* `negative_shift`     — `series.shift(-1)` or `shift(-n)`: the value of a future
  bar moved into the current one.
* `centered_window`    — `rolling(..., center=True)`: the window includes bars
  after the current one.
* `future_index`       — `bars[i + 1]` (or `[idx + k]`): reading the next bar
  while iterating, the classic "signal decided by the entry bar" mistake.
* `whole_series_aggregate` — `max(candles)`, `min(c.close for c in candles)`:
  an aggregate over the entire series, which is the global maximum of the future
  at any bar in the middle.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

#: Loop variables that usually index a candle series.
INDEX_NAMES = frozenset({"i", "j", "k", "n", "idx", "index", "pos", "bar", "bar_idx"})
#: Names that usually hold the whole series (not a window or a single bar).
SERIES_NAMES = frozenset(
    {
        "candles",
        "bars",
        "series",
        "closes",
        "opens",
        "highs",
        "lows",
        "volumes",
        "closes_list",
        "prices",
        "data",
    }
)
AGGREGATES = frozenset({"max", "min", "sum", "sorted"})

HIGH = "high"
MEDIUM = "medium"
LOW = "low"


@dataclass(frozen=True)
class LookaheadFinding:
    """One suspicious line; `severity` says how sure the rule is."""

    path: str
    line: int
    column: int
    rule: str
    severity: str
    message: str

    def describe(self) -> str:
        return f"{self.path}:{self.line}:{self.column} [{self.severity}] {self.rule} — {self.message}"


def _const_int(node: ast.AST) -> int | None:
    """Integer literal, possibly negated."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _const_int(node.operand)
        return None if value is None else -value
    return None


def _shift_argument(call: ast.Call) -> ast.AST | None:
    """The argument of `shift(...)`: positional first, then `periods=`."""
    if call.args:
        return call.args[0]
    for keyword in call.keywords:
        if keyword.arg == "periods":
            return keyword.value
    return None


def _is_series(node: ast.AST) -> bool:
    """Name or attribute that looks like the whole series."""
    if isinstance(node, ast.Name):
        return node.id.lower() in SERIES_NAMES
    if isinstance(node, ast.Attribute):
        return node.attr.lower() in SERIES_NAMES
    return False


def _is_comprehension_over_series(node: ast.AST) -> bool:
    if not isinstance(node, ast.GeneratorExp) and not isinstance(node, ast.ListComp):
        return False
    return any(_is_series(generator.iter) for generator in node.generators)


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.findings: list[LookaheadFinding] = []

    def _add(self, node: ast.AST, rule: str, severity: str, message: str) -> None:
        self.findings.append(
            LookaheadFinding(
                path=self.path,
                line=getattr(node, "lineno", 0),
                column=getattr(node, "col_offset", 0),
                rule=rule,
                severity=severity,
                message=message,
            )
        )

    # `series.shift(-1)` and `rolling(..., center=True)` ──────────────────────
    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr == "shift":
                argument = _shift_argument(node)
                periods = _const_int(argument) if argument is not None else None
                if periods is not None and periods < 0:
                    self._add(
                        node,
                        "negative_shift",
                        HIGH,
                        f"shift({periods}) moves a future bar into the current one",
                    )
            if func.attr in {"rolling", "expanding", "ewm"}:
                for keyword in node.keywords:
                    if (
                        keyword.arg == "center"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is True
                    ):
                        self._add(
                            node,
                            "centered_window",
                            HIGH,
                            f"{func.attr}(center=True) includes bars after the current one",
                        )
        self.generic_visit(node)

    # `bars[i + 1]` ───────────────────────────────────────────────────────────
    def visit_Subscript(self, node: ast.Subscript) -> None:
        index = node.slice
        if isinstance(index, ast.BinOp) and isinstance(index.op, ast.Add):
            left, right = index.left, index.right
            if not isinstance(left, ast.Name):
                left, right = right, left
            step = _const_int(right)
            if (
                isinstance(left, ast.Name)
                and step is not None
                and step > 0
                and left.id.lower() in INDEX_NAMES
            ):
                self._add(
                    node,
                    "future_index",
                    MEDIUM,
                    f"reads the series at '{left.id} + {step}' — the next bar "
                    f"is not closed when a decision is made on '{left.id}'",
                )
        self.generic_visit(node)


def _aggregate_findings(tree: ast.AST, path: str) -> list[LookaheadFinding]:
    """`max`/`min`/`sum`/`sorted` over the whole series (not over a slice/window)."""
    findings: list[LookaheadFinding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = None
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            name = func.attr
        if name not in AGGREGATES:
            continue
        for argument in node.args:
            whole = _is_series(argument) or _is_comprehension_over_series(argument)
            if whole:
                findings.append(
                    LookaheadFinding(
                        path=path,
                        line=getattr(node, "lineno", 0),
                        column=getattr(node, "col_offset", 0),
                        rule="whole_series_aggregate",
                        severity=LOW,
                        message=f"{name}() over the whole series: at bar i it knows "
                        f"bars after i",
                    )
                )
                break
    return findings


def scan_source(source: str, filename: str = "<string>") -> list[LookaheadFinding]:
    """All findings in one module's source text, sorted by line."""
    tree = ast.parse(source, filename=filename)
    scanner = _Scanner(filename)
    scanner.visit(tree)
    findings = scanner.findings + _aggregate_findings(tree, filename)
    return sorted(findings, key=lambda item: (item.line, item.column, item.rule))


def scan_file(path: Path) -> list[LookaheadFinding]:
    """Scan one Python file; a file that does not parse is reported as a finding."""
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as error:  # pragma: no cover - unreadable file is an environment issue
        return [
            LookaheadFinding(
                path=str(path),
                line=0,
                column=0,
                rule="unreadable",
                severity=LOW,
                message=str(error),
            )
        ]
    try:
        return scan_source(source, str(path))
    except SyntaxError as error:
        return [
            LookaheadFinding(
                path=str(path),
                line=error.lineno or 0,
                column=error.offset or 0,
                rule="syntax_error",
                severity=LOW,
                message=str(error),
            )
        ]


def scan_paths(paths: Iterable[Path]) -> list[LookaheadFinding]:
    """Scan files and directories (recursively, `.py` only, no `__pycache__`)."""
    findings: list[LookaheadFinding] = []
    for item in paths:
        if item.is_dir():
            for file in sorted(item.rglob("*.py")):
                if "__pycache__" in file.parts:
                    continue
                findings.extend(scan_file(file))
        elif item.suffix == ".py":
            findings.extend(scan_file(item))
    return findings


def scan_package(module_file: str | Path) -> list[LookaheadFinding]:
    """Scan the package that holds `module_file` (all `.py` next to it)."""
    file = Path(module_file).resolve()
    return scan_paths([file.parent])
