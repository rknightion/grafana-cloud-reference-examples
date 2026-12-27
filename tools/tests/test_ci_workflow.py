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


def test_release_workflow_fans_out_common_library_releases() -> None:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]

    fanout_jobs = [
        job
        for name, job in jobs.items()
        if name not in {"release-please", "arm-automerge", "attach-bundles"}
        and (
            job.get("needs") == "release-please"
            or (isinstance(job.get("needs"), list) and "release-please" in job["needs"])
        )
        and "needs.release-please.outputs.tags" in str(job.get("if", ""))
    ]
    assert fanout_jobs, (
        "release.yml must run a fan-out job on needs.release-please.outputs.tags "
        "to trigger releases for examples vendoring released common libraries"
    )
    rendered = yaml.safe_dump(fanout_jobs)
    assert "common-python" in rendered and "common-nodejs" in rendered, (
        "release fan-out job must cover both common-python and common-nodejs releases"
    )
    assert "broker-token" in rendered, (
        "release fan-out job must mint the scoped release App token so PRs trigger CI and releases"
    )
