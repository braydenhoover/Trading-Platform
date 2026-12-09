"""Guard tests for the import-linter contracts.

P0-6: the order path cannot import AI code.
P1-4: the domain model and the risk engine cannot import I/O code.
P5-1: strategies are pure too, and never import AI code.

Runs import-linter against the real tree (must pass) and against a temporary
copy with a planted forbidden import in each guarded package (must fail).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
LINT_IMPORTS = Path(sys.executable).with_name("lint-imports")

GUARDED = ["domain", "risk", "execution", "brokers", "audit", "strategy"]
FORBIDDEN = ["import anthropic", "from openai import OpenAI", "from tradeplat import ai"]

PURE = ["domain", "risk", "strategy"]
IMPURE = [
    "import sqlalchemy",
    "import psycopg",
    "from fastapi import FastAPI",
    "import httpx2",
    "from tradeplat import db",
    "from tradeplat.audit import store",
    "from tradeplat import brokers",
]


def _lint_imports(cwd: Path, src: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(src)}
    return subprocess.run(
        [str(LINT_IMPORTS), "--no-cache"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_real_tree_keeps_the_contract() -> None:
    result = _lint_imports(BACKEND, BACKEND / "src")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 kept, 0 broken" in result.stdout


def _plant(tmp_path: Path, package: str, statement: str) -> subprocess.CompletedProcess[str]:
    shutil.copytree(BACKEND / "src", tmp_path / "src")
    shutil.copy(BACKEND / "pyproject.toml", tmp_path / "pyproject.toml")
    target = tmp_path / "src" / "tradeplat" / package / "planted.py"
    target.write_text(f"{statement}\n")

    return _lint_imports(tmp_path, tmp_path / "src")


@pytest.mark.parametrize("package", GUARDED)
@pytest.mark.parametrize("statement", FORBIDDEN)
def test_planted_ai_import_breaks_the_contract(
    tmp_path: Path, package: str, statement: str
) -> None:
    result = _plant(tmp_path, package, statement)
    assert result.returncode != 0, result.stdout
    assert "never imports AI code BROKEN" in result.stdout


@pytest.mark.parametrize("package", PURE)
@pytest.mark.parametrize("statement", IMPURE)
def test_planted_io_import_breaks_purity(tmp_path: Path, package: str, statement: str) -> None:
    result = _plant(tmp_path, package, statement)
    assert result.returncode != 0, result.stdout
    assert "are pure (no I/O) BROKEN" in result.stdout
