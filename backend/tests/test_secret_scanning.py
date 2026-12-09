"""P0-1 guard test: gitleaks blocks a commit that contains a planted fake key.

Fake keys are generated at runtime so no key-shaped string ever lives in this
repository (which would also trip the real pre-commit hook). gitleaks is run
with the same subcommand the pre-commit hook uses: ``git --pre-commit --staged``.

If the gitleaks binary is missing, these tests FAIL rather than skip: a skipped
guard is not a guard.
"""

from __future__ import annotations

import secrets
import shutil
import string
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

GITLEAKS_LEAK_EXIT_CODE = 1


def _random(alphabet: str, length: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _fake_aws_access_key() -> str:
    return "AKIA" + _random(string.ascii_uppercase + "234567", 16)


def _fake_github_token() -> str:
    return "ghp_" + _random(string.ascii_letters + string.digits, 36)


# No vowels, and a digit after every letter: gitleaks' generic-api-key rule skips
# any match containing one of its stopwords (case-insensitive, e.g. "vpn"), so a
# plain random string was caught only ~99% of the time and made CI flaky. Letters
# never touch each other here, so no stopword can appear.
_SPARSE_LETTERS = "BCDFGHJKLMNPQRSTVWXZbcdfghjkmnpqrstvwxz"
_SPARSE_DIGITS = "23456789"


def _fake_broker_secret() -> str:
    # 40 characters, about 4 bits each; assigned to a secret-looking name below, so
    # gitleaks' generic-api-key rule (keyword + entropy) must catch it.
    return "".join(
        secrets.choice(_SPARSE_LETTERS) + secrets.choice(_SPARSE_DIGITS) for _ in range(20)
    )


@pytest.fixture(scope="module")
def gitleaks() -> str:
    path = shutil.which("gitleaks")
    if path is None:
        pytest.fail("gitleaks binary not found on PATH; install it (see README). Guard cannot run.")
    return path


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _scan_staged(
    gitleaks: str, repo: Path, filename: str, content: str
) -> subprocess.CompletedProcess[str]:
    _git(repo, "init", "-q")
    (repo / filename).write_text(content)
    _git(repo, "add", filename)
    return subprocess.run(
        [gitleaks, "git", "--pre-commit", "--staged", "--redact", "--no-banner", str(repo)],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "make_secret",
    [_fake_aws_access_key, _fake_github_token, _fake_broker_secret],
    ids=["aws-key", "github-token", "generic-broker-secret"],
)
def test_planted_fake_key_is_caught(
    gitleaks: str, tmp_path: Path, make_secret: Callable[[], str]
) -> None:
    secret = make_secret()
    result = _scan_staged(gitleaks, tmp_path, "config.py", f'ALPACA_API_SECRET_KEY = "{secret}"\n')

    assert result.returncode == GITLEAKS_LEAK_EXIT_CODE, result.stdout + result.stderr
    # --redact must keep the secret out of the scanner's own output.
    assert secret not in result.stdout + result.stderr


def test_clean_file_passes(gitleaks: str, tmp_path: Path) -> None:
    result = _scan_staged(gitleaks, tmp_path, "clean.py", 'GREETING = "hello"\n')
    assert result.returncode == 0, result.stdout + result.stderr
