"""Exercise the publication scan in isolated Git repositories."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path, PurePosixPath

import pytest

SCAN = Path(__file__).resolve().parents[2] / "scripts" / "public-release-scan.sh"
AEM_FIXTURE = "examples/adobe-aem/fixtures/author_aemerror.log"
LEGACY_DOC = "backlog/docs/doc-0001 - Agent-fan-out-protocol-canonical.md"
TREE = "the working tree"
HISTORY = "reachable Git history"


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
    tmp_path: Path, directory: str, location: str, filename: str, expected: int
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture", *args],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
            timeout=10,
        )

    git("init", "--quiet", "--template=")
    fixture = repo / filename
    fixture.parent.mkdir(parents=True, exist_ok=True)
    synthetic_path = PurePosixPath("/", directory, "fixture-user", "sample.txt")
    fixture.write_text(f"{synthetic_path}\n", encoding="utf-8")
    if location == HISTORY:
        git("add", "--", filename)
        git("commit", "--quiet", "-m", "add sample")
        git("rm", "--quiet", "--", filename)
        git("commit", "--quiet", "-m", "remove sample")

    patterns = tmp_path / "patterns.txt"
    patterns.write_text("^test-environment-marker$\n", encoding="utf-8")
    result = subprocess.run(
        [str(SCAN), "--patterns-file", str(patterns)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    if expected:
        assert f"{filename}:1:{synthetic_path}" in result.stdout
        assert f"in {location}" in result.stderr
