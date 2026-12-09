"""P5-3: the start script refuses to run without keys or Docker, before touching anything."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "paper-trade.sh"
BASH = shutil.which("bash") or "/bin/bash"


def _run(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    # A PATH with only what the script needs before its checks: no docker, no uv.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("dirname",):
        found = shutil.which(tool)
        assert found
        (bin_dir / tool).symlink_to(found)
    return subprocess.run(
        [BASH, str(SCRIPT)],
        env={"PATH": str(bin_dir), **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_script_is_valid_bash() -> None:
    subprocess.run([BASH, "-n", str(SCRIPT)], check=True)


def test_script_runs_paper_strategy_with_operator_prompt() -> None:
    text = SCRIPT.read_text()
    assert "--strategy spy_trend --ask-to-arm" in text
    assert "TRADING_MODE=paper" in text
    assert "set -x" not in text  # would echo passwords


def test_refuses_without_keys(tmp_path: Path) -> None:
    result = _run(tmp_path, {})
    assert result.returncode == 2
    assert "paper keys are not set" in result.stdout


@pytest.mark.parametrize("prefix", ["APCA", "ALPACA"])
def test_refuses_without_docker_and_never_prints_keys(tmp_path: Path, prefix: str) -> None:
    key, secret = "fake-key-id-script", "fake-secret-script"
    result = _run(tmp_path, {f"{prefix}_API_KEY_ID": key, f"{prefix}_API_SECRET_KEY": secret})
    assert result.returncode == 2
    assert "Docker is not installed" in result.stdout
    for leaked in (key, secret):
        assert leaked not in result.stdout + result.stderr
