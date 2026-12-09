"""P5-3: the start script refuses to run without keys or Docker, before touching anything.

P5-6: keys can come from the macOS Keychain (D-052); a fake ``security`` tool stands in.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "paper-trade.sh"
BASH = shutil.which("bash") or "/bin/bash"


FAKE_KEY, FAKE_SECRET = "fake-keychain-key-id", "fake-keychain-secret"

# Stands in for macOS `security`: logs its arguments, serves two fake items.
FAKE_SECURITY = f"""#!{BASH}
echo "$*" >> "$SECURITY_LOG"
if [ "$1" = find-generic-password ]; then
  case "$*" in
    *"-a key_id"*) echo {FAKE_KEY} ;;
    *"-a secret_key"*) echo {FAKE_SECRET} ;;
  esac
fi
"""


def _run(
    tmp_path: Path,
    env: dict[str, str],
    *args: str,
    keychain: bool = False,
) -> subprocess.CompletedProcess[str]:
    # A PATH with only what the script needs before its checks: no docker, no uv.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if keychain:
        fake = bin_dir / "security"
        fake.write_text(FAKE_SECURITY)
        fake.chmod(0o755)
        env = {**env, "SECURITY_LOG": str(tmp_path / "security.log")}
    for tool in ("dirname",):
        found = shutil.which(tool)
        assert found
        (bin_dir / tool).symlink_to(found)
    return subprocess.run(
        [BASH, str(SCRIPT), *args],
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
    assert '--strategy "$STRATEGY" --ask-to-arm' in text
    assert 'STRATEGY="${STRATEGY:-core_momentum}"' in text
    assert "TRADING_MODE=paper" in text
    assert "set -x" not in text  # would echo passwords


def test_refuses_without_keys(tmp_path: Path) -> None:
    result = _run(tmp_path, {})
    assert result.returncode == 2
    assert "keys were not found" in result.stdout
    assert "--save-keys" in result.stdout


@pytest.mark.parametrize("prefix", ["APCA", "ALPACA"])
def test_refuses_without_docker_and_never_prints_keys(tmp_path: Path, prefix: str) -> None:
    key, secret = "fake-key-id-script", "fake-secret-script"
    result = _run(tmp_path, {f"{prefix}_API_KEY_ID": key, f"{prefix}_API_SECRET_KEY": secret})
    assert result.returncode == 2
    assert "Docker is not installed" in result.stdout
    for leaked in (key, secret):
        assert leaked not in result.stdout + result.stderr


def test_reads_keys_from_the_keychain_without_printing_them(tmp_path: Path) -> None:
    result = _run(tmp_path, {}, keychain=True)
    assert result.returncode == 2
    assert "Docker is not installed" in result.stdout  # got past the key check
    log = (tmp_path / "security.log").read_text()
    assert "find-generic-password -s tradeplat-alpaca-paper -a key_id -w" in log
    assert "find-generic-password -s tradeplat-alpaca-paper -a secret_key -w" in log
    for leaked in (FAKE_KEY, FAKE_SECRET):
        assert leaked not in result.stdout + result.stderr


def test_environment_keys_win_over_the_keychain(tmp_path: Path) -> None:
    env = {"APCA_API_KEY_ID": "env-key", "APCA_API_SECRET_KEY": "env-secret"}
    result = _run(tmp_path, env, keychain=True)
    assert "Docker is not installed" in result.stdout
    assert not (tmp_path / "security.log").exists()


def test_save_keys_prompts_through_security_and_never_takes_a_key_argument(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, {}, "--save-keys", keychain=True)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (tmp_path / "security.log").read_text().splitlines()
    assert len(calls) == 2
    for call, account in zip(calls, ("key_id", "secret_key"), strict=True):
        assert call.startswith("add-generic-password -U -s tradeplat-alpaca-paper")
        assert f"-a {account}" in call
        # -w last with no value: security prompts, so the key is never on a command line.
        assert call.endswith(" -w")


def test_save_keys_without_keychain(tmp_path: Path) -> None:
    result = _run(tmp_path, {}, "--save-keys")
    assert result.returncode == 2
    assert "Keychain is not available" in result.stdout
