"""Fan out shared library releases to the examples that vendor them.

Run through `just fanout-common`, never directly.

release-please tracks each package by commits under its own directory, so a
release of `common/python` (`common-python-vX.Y.Z`) or `common/nodejs`
(`common-nodejs-vX.Y.Z`) does not by itself touch any `examples/<name>/`
directory. This tool discovers every non-planned example that depends on a
released shared library, bumps that example's dependency floor to `>=X.Y.Z`,
and (with `--open-pr`) opens or updates an auto-mergeable pull request so
release-please cuts updated bundles for every consumer without unifying
example versions.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BRANCH = "common-fanout/sync"
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_FLOOR_RE = re.compile(r"^>=\s*(\d+\.\d+\.\d+)$")
_PEP508_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*(.*)$")
_TAG_RE = re.compile(r"^(?P<component>[a-z0-9-]+)-v(?P<version>\d+\.\d+\.\d+)$")


@dataclass(frozen=True)
class CommonLibrary:
    component: str
    repo_path: str
    package_name: str
    ecosystem: str


COMMON_LIBRARIES: tuple[CommonLibrary, ...] = (
    CommonLibrary(
        component="common-python",
        repo_path="common/python",
        package_name="grafana-cloud-common",
        ecosystem="python",
    ),
    CommonLibrary(
        component="common-nodejs",
        repo_path="common/nodejs",
        package_name="@grafana-cloud/common",
        ecosystem="node",
    ),
)
COMMON_BY_COMPONENT: dict[str, CommonLibrary] = {lib.component: lib for lib in COMMON_LIBRARIES}


@dataclass(frozen=True)
class BumpResult:
    example: str
    component: str
    target_version: str
    previous_spec: str
    new_spec: str
    manifest_path: Path


def parse_semver(version: str) -> tuple[int, int, int] | None:
    """Parse an exact `X.Y.Z` version string into a comparable tuple."""
    match = _SEMVER_RE.match(version.strip())
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def parse_floor(spec: str) -> tuple[int, int, int] | None:
    """Parse a `>=X.Y.Z` lower-bound specifier into a comparable tuple."""
    match = _FLOOR_RE.match(spec.strip())
    if match is None:
        return None
    return parse_semver(match.group(1))


def normalize_python_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_python_dependency(
    dependencies: Sequence[str], package_name: str
) -> tuple[str, tuple[int, int, int] | None] | None:
    """Return `(raw_entry, floor_tuple)` for `package_name` if present."""
    target = normalize_python_name(package_name)
    for dep in dependencies:
        match = _PEP508_RE.match(dep)
        if match is None:
            continue
        if normalize_python_name(match.group(1)) != target:
            continue
        return dep, parse_floor(match.group(3))
    return None


def parse_node_dependency(
    dependencies: dict[str, Any], package_name: str
) -> tuple[str, tuple[int, int, int] | None] | None:
    """Return `(raw_spec, floor_tuple)` for `package_name` if present."""
    if package_name not in dependencies:
        return None
    raw = str(dependencies[package_name])
    return raw, parse_floor(raw)


def parse_common_tags(tags: Sequence[str]) -> dict[str, str]:
    """Extract `{component: highest_version}` for shared-library release tags."""
    selected: dict[str, tuple[tuple[int, int, int], str]] = {}
    for tag in tags:
        match = _TAG_RE.match(tag.strip())
        if match is None:
            continue
        component = match.group("component")
        version = match.group("version")
        if component not in COMMON_BY_COMPONENT:
            continue
        parsed = parse_semver(version)
        if parsed is None:
            continue
        previous = selected.get(component)
        if previous is None or parsed > previous[0]:
            selected[component] = (parsed, version)
    return {component: version for component, (_parsed, version) in sorted(selected.items())}


def common_library_versions(repo_root: Path) -> dict[str, str]:
    """Read current versions of all shared libraries from their manifests."""
    versions: dict[str, str] = {}
    for lib in COMMON_LIBRARIES:
        if lib.ecosystem == "python":
            pyproject = tomllib.loads(
                (repo_root / lib.repo_path / "pyproject.toml").read_text(encoding="utf-8")
            )
            versions[lib.component] = str(pyproject["project"]["version"])
        elif lib.ecosystem == "node":
            pkg = json.loads(
                (repo_root / lib.repo_path / "package.json").read_text(encoding="utf-8")
            )
            versions[lib.component] = str(pkg["version"])
    return versions


def discover_common_consumers(
    repo_root: Path, release_config: dict[str, Any]
) -> dict[str, list[Path]]:
    """Map each shared-library component to non-planned example paths depending on it."""
    consumers: dict[str, list[Path]] = {lib.component: [] for lib in COMMON_LIBRARIES}
    packages = release_config.get("packages", {})

    for pkg_path in sorted(packages):
        if not pkg_path.startswith("examples/"):
            continue
        example_dir = repo_root / pkg_path
        manifest_path = example_dir / "example.yaml"
        if not manifest_path.is_file():
            continue
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        if manifest.get("status") == "planned":
            continue

        pyproject_path = example_dir / "pyproject.toml"
        if pyproject_path.is_file():
            pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
            deps = [str(d) for d in pyproject.get("project", {}).get("dependencies", [])]
            if parse_python_dependency(deps, "grafana-cloud-common") is not None:
                consumers["common-python"].append(example_dir)

        pkg_json_path = example_dir / "package.json"
        if pkg_json_path.is_file():
            pkg_json = json.loads(pkg_json_path.read_text(encoding="utf-8"))
            if parse_node_dependency(pkg_json.get("dependencies", {}), "@grafana-cloud/common"):
                consumers["common-nodejs"].append(example_dir)

    return consumers


def _rewrite_python_dependency(
    pyproject_text: str, package_name: str, target_version: str
) -> tuple[str, str, str, bool]:
    parsed = tomllib.loads(pyproject_text)
    deps = [str(d) for d in parsed.get("project", {}).get("dependencies", [])]
    found = parse_python_dependency(deps, package_name)
    if found is None:
        return pyproject_text, "", "", False

    raw_entry, current_floor = found
    target_tuple = parse_semver(target_version)
    if target_tuple is None:
        raise ValueError(f"invalid target version: {target_version!r}")
    if current_floor is not None and current_floor >= target_tuple:
        return pyproject_text, raw_entry, raw_entry, False

    match = _PEP508_RE.match(raw_entry)
    if match is None:
        raise ValueError(f"could not parse dependency entry: {raw_entry!r}")
    extras = match.group(2) or ""
    new_entry = f"{match.group(1)}{extras}>={target_version}"

    pattern = re.compile(
        r"""(["'])""" + re.escape(raw_entry) + r"""\1""",
    )
    updated_text, count = pattern.subn(
        lambda m: f"{m.group(1)}{new_entry}{m.group(1)}",
        pyproject_text,
        count=1,
    )
    if count != 1:
        raise ValueError(f"could not rewrite {raw_entry!r} uniquely in pyproject.toml")
    # Verify the rewritten TOML parses cleanly and carries the updated floor.
    recheck = tomllib.loads(updated_text)
    recheck_deps = [str(d) for d in recheck.get("project", {}).get("dependencies", [])]
    recheck_found = parse_python_dependency(recheck_deps, package_name)
    if recheck_found is None or recheck_found[1] != target_tuple:
        raise ValueError(f"rewritten pyproject.toml did not preserve {new_entry!r}")
    return updated_text, raw_entry, new_entry, True


def _rewrite_node_dependency(
    pkg_json_text: str, package_name: str, target_version: str
) -> tuple[str, str, str, bool]:
    pkg = json.loads(pkg_json_text)
    deps = pkg.get("dependencies")
    if not isinstance(deps, dict):
        return pkg_json_text, "", "", False
    found = parse_node_dependency(deps, package_name)
    if found is None:
        return pkg_json_text, "", "", False

    raw_spec, current_floor = found
    target_tuple = parse_semver(target_version)
    if target_tuple is None:
        raise ValueError(f"invalid target version: {target_version!r}")
    if current_floor is not None and current_floor >= target_tuple:
        return pkg_json_text, raw_spec, raw_spec, False

    new_spec = f">={target_version}"
    deps[package_name] = new_spec
    return json.dumps(pkg, indent=2) + "\n", raw_spec, new_spec, True


def apply_common_floor_bumps(
    repo_root: Path,
    release_config: dict[str, Any],
    target_versions: dict[str, str],
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[list[BumpResult], list[Path]]:
    """Bump shared-library dependency floors in consuming examples.

    Returns `(bumps, changed_paths)` relative to `repo_root`.
    """
    consumers = discover_common_consumers(repo_root, release_config)
    bumps: list[BumpResult] = []
    changed_paths: list[Path] = []
    python_changed = False
    node_changed = False

    for component, target_version in sorted(target_versions.items()):
        lib = COMMON_BY_COMPONENT.get(component)
        if lib is None:
            continue
        for example_dir in consumers.get(component, []):
            if lib.ecosystem == "python":
                manifest_path = example_dir / "pyproject.toml"
                original = manifest_path.read_text(encoding="utf-8")
                updated, prev_spec, new_spec, changed = _rewrite_python_dependency(
                    original, lib.package_name, target_version
                )
                if changed:
                    manifest_path.write_text(updated, encoding="utf-8")
                    python_changed = True
                    rel = manifest_path.relative_to(repo_root)
                    if rel not in changed_paths:
                        changed_paths.append(rel)
                    bumps.append(
                        BumpResult(
                            example=example_dir.name,
                            component=component,
                            target_version=target_version,
                            previous_spec=prev_spec,
                            new_spec=new_spec,
                            manifest_path=rel,
                        )
                    )
            elif lib.ecosystem == "node":
                manifest_path = example_dir / "package.json"
                original = manifest_path.read_text(encoding="utf-8")
                updated, prev_spec, new_spec, changed = _rewrite_node_dependency(
                    original, lib.package_name, target_version
                )
                if changed:
                    manifest_path.write_text(updated, encoding="utf-8")
                    node_changed = True
                    rel = manifest_path.relative_to(repo_root)
                    if rel not in changed_paths:
                        changed_paths.append(rel)
                    bumps.append(
                        BumpResult(
                            example=example_dir.name,
                            component=component,
                            target_version=target_version,
                            previous_spec=prev_spec,
                            new_spec=new_spec,
                            manifest_path=rel,
                        )
                    )

    if python_changed and (repo_root / "uv.lock").is_file():
        uv_lock_before = (repo_root / "uv.lock").read_text(encoding="utf-8")
        run_cmd(["uv", "lock", "--offline"], cwd=repo_root, check=True, text=True)
        if (repo_root / "uv.lock").read_text(encoding="utf-8") != uv_lock_before:
            changed_paths.append(Path("uv.lock"))

    if node_changed and (repo_root / "package-lock.json").is_file():
        npm_lock_before = (repo_root / "package-lock.json").read_text(encoding="utf-8")
        run_cmd(
            ["npm", "install", "--package-lock-only", "--ignore-scripts"],
            cwd=repo_root,
            check=True,
            text=True,
        )
        if (repo_root / "package-lock.json").read_text(encoding="utf-8") != npm_lock_before:
            changed_paths.append(Path("package-lock.json"))

    return bumps, changed_paths


def build_commit_and_pr_message(
    bumps: Sequence[BumpResult], target_versions: dict[str, str]
) -> tuple[str, str]:
    summary_parts = [
        f"{component} {version}" for component, version in sorted(target_versions.items())
    ]
    title = f"deps: vendor {', '.join(summary_parts)}"
    tags = [f"{component}-v{version}" for component, version in sorted(target_versions.items())]
    lines = [
        "Update shared-library dependency floors in consuming examples so release-please",
        "builds and attaches updated example bundles:",
        "",
    ]
    for bump in bumps:
        lines.append(
            f"- `{bump.example}`: `{bump.previous_spec}` -> `{bump.new_spec}` "
            f"(`{bump.manifest_path.as_posix()}`)"
        )
    lines.extend(["", f"Task: none, automated fan-out from {', '.join(tags)}"])
    return title, "\n".join(lines)


def _gh_api(
    repo: str,
    endpoint: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    jq: str | None = None,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    cmd = ["gh", "api", "--method", method, f"repos/{repo}/{endpoint}"]
    if jq is not None:
        cmd.extend(["--jq", jq])
    if payload is not None:
        cmd.extend(["--input", "-"])
    result = run_cmd(
        cmd,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


_PR_LIST_JSON_FIELDS = (
    "number,url,isCrossRepository,headRepositoryOwner,headRepository,"
    "baseRefName,headRefName,headRefOid"
)


def _split_repo_slug(repo: str) -> tuple[str, str]:
    owner, sep, repo_name = repo.partition("/")
    if not sep or not owner or not repo_name or "/" in repo_name:
        raise ValueError(f"invalid repository slug {repo!r}: expected owner/name")
    return owner, repo_name


def _select_same_repo_fanout_pr(
    prs: Sequence[dict[str, Any]],
    *,
    owner: str,
    repo_name: str,
    branch: str,
    base_branch: str = "main",
) -> dict[str, Any] | None:
    """Return the open PR owned by `owner/repo_name` from `branch` into `base_branch`."""
    expected_owner = owner.casefold()
    expected_repo = repo_name.casefold()
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        number = pr.get("number")
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        if pr.get("isCrossRepository") is not False:
            continue
        head_owner = pr.get("headRepositoryOwner")
        head_repo = pr.get("headRepository")
        if not isinstance(head_owner, dict) or not isinstance(head_repo, dict):
            continue
        head_login = head_owner.get("login")
        head_name = head_repo.get("name")
        if not isinstance(head_login, str) or not isinstance(head_name, str):
            continue
        if head_login.casefold() != expected_owner or head_name.casefold() != expected_repo:
            continue
        if pr.get("baseRefName") != base_branch:
            continue
        if pr.get("headRefName") != branch:
            continue
        return pr
    return None


def open_or_update_fanout_pr(
    repo_root: Path,
    repo: str,
    bumps: Sequence[BumpResult],
    changed_paths: Sequence[Path],
    target_versions: dict[str, str],
    *,
    branch: str = DEFAULT_BRANCH,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    """Commit `changed_paths` via GitHub Git Data API, open/update PR, and arm auto-merge."""
    owner, repo_name = _split_repo_slug(repo)
    title, body = build_commit_and_pr_message(bumps, target_versions)

    base_sha = run_cmd(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    base_tree_sha = run_cmd(
        ["git", "rev-parse", "HEAD^{tree}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    tree_entries: list[dict[str, str]] = []
    for rel_path in changed_paths:
        content_b64 = base64.b64encode((repo_root / rel_path).read_bytes()).decode("ascii")
        blob_sha = _gh_api(
            repo,
            "git/blobs",
            method="POST",
            payload={"content": content_b64, "encoding": "base64"},
            jq=".sha",
            run_cmd=run_cmd,
        )
        tree_entries.append(
            {
                "path": rel_path.as_posix(),
                "mode": "100644",
                "type": "blob",
                "sha": blob_sha,
            }
        )

    new_tree_sha = _gh_api(
        repo,
        "git/trees",
        method="POST",
        payload={"base_tree": base_tree_sha, "tree": tree_entries},
        jq=".sha",
        run_cmd=run_cmd,
    )
    commit_sha = _gh_api(
        repo,
        "git/commits",
        method="POST",
        payload={
            "message": f"{title}\n\n{body}",
            "tree": new_tree_sha,
            "parents": [base_sha],
        },
        jq=".sha",
        run_cmd=run_cmd,
    )

    ref_check = run_cmd(
        ["gh", "api", f"repos/{repo}/git/ref/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if ref_check.returncode == 0:
        _gh_api(
            repo,
            f"git/refs/heads/{branch}",
            method="PATCH",
            payload={"sha": commit_sha, "force": True},
            run_cmd=run_cmd,
        )
    else:
        _gh_api(
            repo,
            "git/refs",
            method="POST",
            payload={"ref": f"refs/heads/{branch}", "sha": commit_sha},
            run_cmd=run_cmd,
        )

    pr_list_raw = run_cmd(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--base",
            "main",
            "--head",
            branch,
            "--limit",
            "100",
            "--json",
            _PR_LIST_JSON_FIELDS,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    prs = json.loads(pr_list_raw) if pr_list_raw else []
    if not isinstance(prs, list):
        raise TypeError(
            f"unexpected gh pr list output: expected JSON array, got {type(prs).__name__}"
        )
    existing = _select_same_repo_fanout_pr(
        prs,
        owner=owner,
        repo_name=repo_name,
        branch=branch,
    )

    if existing is not None:
        pr_number = int(existing["number"])
        run_cmd(
            ["gh", "pr", "edit", str(pr_number), "--repo", repo, "--title", title, "--body", body],
            capture_output=True,
            text=True,
            check=True,
        )
    else:
        pr_url = run_cmd(
            [
                "gh",
                "pr",
                "create",
                "--repo",
                repo,
                "--base",
                "main",
                "--head",
                branch,
                "--title",
                title,
                "--body",
                body,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        pr_number = int(pr_url.rstrip("/").rsplit("/", 1)[-1])

    automerge = run_cmd(
        [
            "gh",
            "pr",
            "merge",
            str(pr_number),
            "--repo",
            repo,
            "--auto",
            "--squash",
            "--match-head-commit",
            commit_sha,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if automerge.returncode != 0:
        output = f"{automerge.stdout}\n{automerge.stderr}"
        if "is in clean status" in output:
            run_cmd(
                [
                    "gh",
                    "pr",
                    "merge",
                    str(pr_number),
                    "--repo",
                    repo,
                    "--squash",
                    "--match-head-commit",
                    commit_sha,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
        else:
            raise subprocess.CalledProcessError(
                automerge.returncode,
                automerge.args,
                output=automerge.stdout,
                stderr=automerge.stderr,
            )

    return pr_number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="*", help="release tag(s) such as common-python-v0.3.2")
    parser.add_argument(
        "--tags-json",
        default=None,
        help="JSON array of release tags; defaults to COMMON_TAGS env var if no positional tags",
    )
    parser.add_argument(
        "--open-pr",
        action="store_true",
        help="push changes to a branch and open/update an auto-merge PR via gh",
    )
    parser.add_argument(
        "--repo",
        default=os.environ.get("REPO") or os.environ.get("GITHUB_REPOSITORY", ""),
        help="owner/name repository slug for --open-pr",
    )
    parser.add_argument("--branch", default=DEFAULT_BRANCH, help="branch name for --open-pr")
    args = parser.parse_args(argv)

    raw_tags: list[str] = list(args.tags)
    tags_json = args.tags_json
    if not raw_tags and tags_json is None:
        tags_json = os.environ.get("COMMON_TAGS")
    if tags_json is not None:
        loaded = json.loads(tags_json)
        if not isinstance(loaded, list):
            parser.error("--tags-json must decode to a JSON array")
        raw_tags.extend(str(item) for item in loaded)

    target_versions = parse_common_tags(raw_tags)
    if not target_versions:
        print("fanout: no shared-library release tags to propagate")
        return 0

    release_config = json.loads(
        (REPO_ROOT / "release-please-config.json").read_text(encoding="utf-8")
    )
    bumps, changed_paths = apply_common_floor_bumps(REPO_ROOT, release_config, target_versions)
    if not bumps:
        print(f"fanout: all consuming examples already require >= {target_versions}")
        return 0

    for bump in bumps:
        print(f"fanout: {bump.example}: {bump.previous_spec} -> {bump.new_spec}")

    if args.open_pr:
        if not args.repo:
            parser.error("--repo (or REPO / GITHUB_REPOSITORY env var) is required with --open-pr")
        pr_number = open_or_update_fanout_pr(
            REPO_ROOT,
            args.repo,
            bumps,
            changed_paths,
            target_versions,
            branch=args.branch,
        )
        print(f"fanout: updated PR #{pr_number} and armed auto-merge")

    return 0


if __name__ == "__main__":
    sys.exit(main())
