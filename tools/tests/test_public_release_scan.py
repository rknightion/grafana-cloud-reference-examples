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
    _git(repo, "commit", "--quiet", "-m", "add sample")
    _git(repo, "rm", "--quiet", "--", *filenames)
    _git(repo, "commit", "--quiet", "-m", "remove sample")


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
        assert f"{filename}:1:{synthetic_path}" in result.stdout
        assert f"in {location}" in result.stderr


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
    assert f"in {location}" in result.stderr
    hits = result.stdout.splitlines()
    expected = [
        f"sample.txt:2:{token}",
        f"sample.txt:3:{identity}",
        f"sample.txt:5:{arn}",
        f"LICENSE:3:{key_header}",
    ]
    assert len(hits) == len(expected), hits
    for match in expected:
        assert any(hit.endswith(match) for hit in hits), hits


def test_public_release_scan_search_error(repo: Path) -> None:
    result = _scan(repo, pattern="[")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "search command failed with status 2" in result.stderr


def test_public_release_scan_allowlist_error(repo: Path) -> None:
    rg = shutil.which("rg")
    assert rg is not None
    bin_dir = repo.parent / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "rg"
    shim.write_text(
        '#!/bin/sh\nif [ "$1" = -v ]; then exit 2; fi\nexec "$REAL_RG" "$@"\n', encoding="utf-8"
    )
    shim.chmod(0o755)
    (repo / "sample.txt").write_text("GRAFANA_CLOUD_LOKI_TENANT_ID=123456\n", encoding="utf-8")

    result = _scan(
        repo, extra_env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "REAL_RG": rg}
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "search command failed with status 2" in result.stderr
