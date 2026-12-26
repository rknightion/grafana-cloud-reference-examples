"""Validate the dependency review edge in the required CI job graph."""

from pathlib import Path

import yaml


def test_dependency_review_gates_ci_success() -> None:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]

    required = jobs["ci-success"]["needs"]
    assert any(
        jobs[job].get("uses", "").partition("@")[0]
        == "rknightion/.github/.github/workflows/dependency-review.yml"
        for job in required
    ), "ci-success must depend on the shared dependency review job"
