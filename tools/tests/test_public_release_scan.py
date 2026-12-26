"""Exercise the publication scan in isolated Git repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path, PurePosixPath

import pytest

SCAN = Path(__file__).resolve().parents[2] / "scripts" / "public-release-scan.sh"
AEM_FIXTURE = "examples/adobe-aem/fixtures/author_aemerror.log"
LEGACY_DOC = "backlog/docs/doc-0001 - Agent-fan-out-protocol-canonical.md"
TREE = "the working tree"
HISTORY = "reachable Git history"


def _env(repo: Path) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "HOME": str(repo.parent), "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture", *args],
        cwd=repo,
        env=_env(repo),
        check=True,
        capture_output=True,
        timeout=10,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet", "--template=")
    return root


def _scan(
    repo: Path,
    *args: str,
    pattern: str = "^test-environment-marker$",
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCAN), *args],
        cwd=repo,
        env=_env(repo) | {"GCRE_IDENTIFIER_PATTERN": pattern} | (extra_env or {}),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def _retain_only_in_history(repo: Path, *filenames: str) -> None:
    _git(repo, "add", "--", *filenames)
    _git(repo, "commit", "--quiet", "-m", "add sample", "--", *filenames)
    _git(repo, "rm", "--quiet", "--", *filenames)
    _git(repo, "commit", "--quiet", "-m", "remove sample", "--", *filenames)


def _shim(repo: Path, command: str, body: str) -> dict[str, str]:
    executable = shutil.which(command)
    assert executable is not None
    bin_dir = repo.parent / "bin"
    bin_dir.mkdir()
    shim = bin_dir / command
    shim.write_text(f'#!/bin/sh\n{body}\nexec "$REAL_COMMAND" "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "REAL_COMMAND": executable}


@pytest.mark.parametrize(
    ("directory", "location", "filename", "expected"),
    [
        ("Users", TREE, "sample.txt", 1),
        ("home", TREE, AEM_FIXTURE, 1),
        ("Users", HISTORY, LEGACY_DOC, 1),
        ("home", HISTORY, AEM_FIXTURE, 1),
        ("users", TREE, "sample.txt", 0),
        ("Home", HISTORY, "sample.txt", 0),
    ],
)
def test_public_release_scan_paths(
    repo: Path, directory: str, location: str, filename: str, expected: int
) -> None:
    fixture = repo / filename
    fixture.parent.mkdir(parents=True, exist_ok=True)
    synthetic_path = PurePosixPath("/", directory, "fixture-user", "sample.txt")
    fixture.write_text(f"{synthetic_path}\n", encoding="utf-8")
    if location == HISTORY:
        _retain_only_in_history(repo, filename)

    patterns = repo.parent / "patterns.txt"
    patterns.write_text("^test-environment-marker$\n", encoding="utf-8")
    result = _scan(repo, "--patterns-file", str(patterns))
    assert result.returncode == expected, result.stdout + result.stderr
    if expected:
        assert f"found an absolute home path in {location} (matches: 1)" in result.stderr
        assert str(synthetic_path) not in result.stdout + result.stderr


@pytest.mark.parametrize("location", [TREE, HISTORY])
def test_public_release_scan_matches_and_exclusions(repo: Path, location: str) -> None:
    token = "glc_" + "a" * 32
    key_header = "-" * 5 + "BEGIN PRIVATE KEY-----"
    identity = "TEST-ENVIRONMENT-MARKER"
    account = "0" * 12
    arn = f"arn:aws:iam::{account}:role/sample"
    allowed_arn = "arn:aws:iam::123456789012:role/sample"
    tenant = "GRAFANA_CLOUD_LOKI_TENANT_ID"
    (repo / "sample.txt").write_text(
        f"{key_header.lower()}\n{token}\n{identity}\n{allowed_arn}\n{arn}\n", encoding="utf-8"
    )
    (repo / "LICENSE").write_text(f"{token}\n{identity}\n{key_header}\n", encoding="utf-8")
    (repo / "tenant.txt").write_text(f"{tenant}=123456\n", encoding="utf-8")
    if location == HISTORY:
        _retain_only_in_history(repo, "sample.txt", "LICENSE", "tenant.txt")

    result = _scan(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    hits = [
        line for line in result.stderr.splitlines() if line.startswith("public-release scan: found")
    ]
    assert set(hits) == {
        f"public-release scan: found {label} in {location} (matches: 1)"
        for label in (
            "a Grafana Cloud access policy token",
            "source-environment identity",
            "private key material",
            "a real AWS account id in an ARN",
        )
    }
    assert len(hits) == 4
    assert not result.stdout
    for value in (token, identity, key_header, arn):
        assert value not in result.stderr


def test_public_release_scan_search_error(repo: Path) -> None:
    result = _scan(repo, pattern="[")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "search command failed with status 2" in result.stderr


def test_public_release_scan_allowlist_error(repo: Path) -> None:
    env = _shim(repo, "rg", 'if [ "$1" = -v ]; then exit 2; fi')
    (repo / "sample.txt").write_text("GRAFANA_CLOUD_LOKI_TENANT_ID=123456\n", encoding="utf-8")

    result = _scan(repo, extra_env=env)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "search command failed with status 2" in result.stderr


@pytest.mark.parametrize("location", [TREE, HISTORY])
def test_public_release_scan_repair_mixed_allowlist(repo: Path, location: str) -> None:
    allowed_arn = "arn:aws:iam::123456789012:role/sample"
    other_arn = f"arn:aws:iam::{0:012d}:role/other"
    tenant = "GRAFANA_CLOUD_LOKI_TENANT_ID"
    filename = "mixed.txt"
    (repo / filename).write_text(
        f"{allowed_arn} {other_arn}\n{tenant}=1234560 {tenant}=123456\n", encoding="utf-8"
    )
    if location == HISTORY:
        _retain_only_in_history(repo, filename)

    result = _scan(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"found a real AWS account id in an ARN in {location} (matches: 1)" in result.stderr
    assert f"found a real Grafana Cloud tenant id in {location} (matches: 1)" in result.stderr


@pytest.mark.parametrize("pattern", ["fixture-diagnostic-marker", "fixture-diagnostic-marker["])
def test_public_release_scan_repair_redacts_diagnostics(repo: Path, pattern: str) -> None:
    marker = "fixture-diagnostic-marker"
    (repo / "sample.txt").write_text(f"{marker} and adjacent fixture text\n", encoding="utf-8")
    result = _scan(repo, pattern=pattern)
    assert result.returncode == (2 if pattern.endswith("[") else 1), result.stdout + result.stderr
    assert marker not in result.stdout + result.stderr
    assert "adjacent fixture text" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("command", "condition", "status"),
    [
        ("git", '[ "$1" = ls-files ]', 1),
        ("git", '[ "$1" = log ]', 128),
        ("rg", '[ "$1" = --null-data ]', 2),
    ],
)
def test_public_release_scan_repair_structural_error(
    repo: Path, command: str, condition: str, status: int
) -> None:
    env = _shim(
        repo,
        command,
        f"if {condition}; then echo fixture-command-diagnostic >&2; exit {status}; fi",
    )
    result = _scan(repo, extra_env=env)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "fixture-command-diagnostic" not in result.stdout + result.stderr


@pytest.mark.parametrize("location", [TREE, HISTORY])
def test_public_release_scan_structural_matches(repo: Path, location: str) -> None:
    (repo / "nested").mkdir()
    names = ("nested/.env", "nested/fixture-archive.ZIP")
    for name in names:
        (repo / name).touch()
    if location == HISTORY:
        _retain_only_in_history(repo, *names)

    result = _scan(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"forbidden file name in {location}" in result.stderr
    assert f"archive, binary or key container in {location}" in result.stderr
    assert "fixture-archive" not in result.stdout + result.stderr
