"""P0-6 guard test: the order path cannot import AI code.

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

GUARDED = ["risk", "execution", "brokers"]
FORBIDDEN = ["import anthropic", "from openai import OpenAI", "from tradeplat import ai"]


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
    assert "1 kept, 0 broken" in result.stdout


@pytest.mark.parametrize("package", GUARDED)
@pytest.mark.parametrize("statement", FORBIDDEN)
def test_planted_forbidden_import_breaks_the_contract(
    tmp_path: Path, package: str, statement: str
) -> None:
    shutil.copytree(BACKEND / "src", tmp_path / "src")
    shutil.copy(BACKEND / "pyproject.toml", tmp_path / "pyproject.toml")
    target = tmp_path / "src" / "tradeplat" / package / "planted.py"
    target.write_text(f"{statement}\n")

    result = _lint_imports(tmp_path, tmp_path / "src")
    assert result.returncode != 0, result.stdout
    assert "BROKEN" in result.stdout
