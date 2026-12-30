"""Validate the required CI and release job graph."""

from pathlib import Path

import pytest
import yaml


def test_dependency_review_gates_pr_metadata_success() -> None:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/pr-metadata.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]

    required = jobs["pr-metadata-success"]["needs"]
    assert any(
        jobs[job].get("uses", "").partition("@")[0]
        == "rknightion/.github/.github/workflows/pr-metadata.yml"
        and jobs[job].get("with", {}).get("check-dependency-review") is True
        for job in required
    ), (
        "pr-metadata-success must depend on the shared pr-metadata job "
        "with dependency review enabled"
    )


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


@pytest.mark.parametrize("job", ["attach-bundles", "fanout-common-releases"])
def test_release_uv_uses_project_python(job: str) -> None:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
    steps = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    setup = next(
        (step for step in steps if step.get("uses", "").startswith("astral-sh/setup-uv@")), None
    )
    assert setup is not None, f"{job}: setup-uv step is missing"

    inputs = setup.get("with", {})
    assert "python-version-file" not in inputs, (
        f"{job}: setup-uv does not accept python-version-file"
    )
    # The supported python-version input exports UV_PYTHON, overriding .python-version.
    assert not inputs.get("python-version"), f"{job}: let uv read the checked-out .python-version"


def test_release_tag_repair_skips_pr_maintenance() -> None:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    steps = {step["id"]: step for step in jobs["release-please"]["steps"]}

    assert steps["bao"].get("if") == "inputs.tag == ''", "tag repair must not mint a release token"
    assert steps["release"].get("if") == "inputs.tag == ''", "tag repair must skip release-please"
    assert jobs["arm-automerge"].get("if") == "inputs.tag == ''", (
        "tag repair must not touch release PRs"
    )


def test_release_partial_failure_processes_only_emitted_tags() -> None:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/release.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    release = jobs["release-please"]
    steps = {step["id"]: step for step in release["steps"]}

    assert steps["plan"].get("if") == "${{ !cancelled() }}", (
        "planning must run after failure unless cancelled"
    )
    assert steps["plan"]["env"]["OUTPUTS"] == "${{ toJSON(steps.release.outputs) }}"
    assert release["outputs"]["tags"] == "${{ steps.plan.outputs.tags }}"
    assert not steps["release"].get("continue-on-error") and not release.get("continue-on-error"), (
        "release-please failures must remain visible"
    )
    for name in ("attach-bundles", "fanout-common-releases"):
        assert jobs[name]["needs"] == "release-please"
        assert jobs[name].get("if") == (
            "${{ !cancelled() && needs.release-please.outputs.tags != '' "
            "&& needs.release-please.outputs.tags != '[]' }}"
        ), f"{name} must process emitted tags after failure, but not missing or empty output"


def test_bundle_validation_precedes_upload_and_attestation() -> None:
    workflows = Path(__file__).resolve().parents[2] / ".github/workflows"
    ci_jobs = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    release_jobs = yaml.safe_load((workflows / "release.yml").read_text(encoding="utf-8"))["jobs"]

    assert "package" in ci_jobs["ci-success"]["needs"]
    for job, next_action in (
        (ci_jobs["package"], "actions/upload-artifact"),
        (release_jobs["attach-bundles"], "actions/attest-build-provenance"),
    ):
        steps = job["steps"]
        verifier = next(
            (i for i, step in enumerate(steps) if "verify-bundles" in step.get("run", "")), None
        )
        assert verifier is not None, f"bundles must be verified before {next_action}"
        assert job["runs-on"].endswith("-arm"), "Lambda wheels must be imported on arm64"
        assert any(
            step.get("uses", "").startswith(f"{next_action}@") for step in steps[verifier + 1 :]
        )
