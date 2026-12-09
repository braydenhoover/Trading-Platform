"""Phase 2: the risk engine is pure. No clock reads, randomness, files, or network.

import-linter already forbids I/O packages. This catches standard-library escape
hatches it cannot see, by scanning the source of ``tradeplat.risk`` and, since
Phase 5, ``tradeplat.strategy`` (strategies are pure deciders too).
"""

from __future__ import annotations

import ast
from pathlib import Path

import tradeplat.risk
import tradeplat.strategy

PURE_DIRS = [Path(str(m.__file__)).parent for m in (tradeplat.risk, tradeplat.strategy)]

# `time` module calls are covered by FORBIDDEN_MODULES; datetime.time(9, 35) is fine.
FORBIDDEN_CALLS = {"now", "utcnow", "today", "monotonic", "perf_counter", "open", "getenv"}
FORBIDDEN_MODULES = {
    "os",
    "sys",
    "time",
    "random",
    "secrets",
    "socket",
    "subprocess",
    "pathlib",
    "io",
    "logging",
    "structlog",
    "threading",
    "asyncio",
    "urllib",
    "http",
}


def _sources() -> list[Path]:
    files = [f for d in PURE_DIRS for f in sorted(d.glob("*.py"))]
    assert all(any(f.parent == d for f in files) for d in PURE_DIRS)
    return files


def test_risk_imports_no_io_modules() -> None:
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text())):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] not in FORBIDDEN_MODULES, f"{path.name} imports {name}"


def test_risk_never_reads_the_clock_or_files() -> None:
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                assert name not in FORBIDDEN_CALLS, f"{path.name}:{node.lineno} calls {name}()"
