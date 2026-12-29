"""Validate every example against the repo's structural contract.

Run through `just lint` to validate, or `just terraform-digests` to refresh
shared Terraform digests.

Five jobs:

1. Each `examples/*/example.yaml` validates against `common/schemas/example.schema.json`,
   and a non-planned example has the full required file set.
2. The runtime identifier agrees across all three places it appears: the
   manifest, the Terraform variable default, and the CloudFormation parameter
   default. This is the check that stops a runtime bump from being applied in one
   place and silently missed in the other two.
3. Each CloudFormation template satisfies `common/cloudformation/conformance.yaml`.
   CloudFormation reuse here is by copy rather than nested stacks, so this is
   what stops the copies diverging on the things that matter.
4. Every release-please package also bumps its own entry in the workspace lock
   file, so a release does not leave uv.lock or package-lock.json stale.
5. Each example records a digest of the shared Terraform modules it ships, so
   changes to those modules also touch the consumer paths release-please reads.

Exit 0 when everything passes, 1 otherwise, with every failure printed rather
than stopping at the first.
"""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import fanout_common_release
import package_example
import yaml
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
SCHEMA_PATH = REPO_ROOT / "common" / "schemas" / "example.schema.json"
CONFORMANCE_PATH = REPO_ROOT / "common" / "cloudformation" / "conformance.yaml"
RELEASE_CONFIG_PATH = REPO_ROOT / "release-please-config.json"
TERRAFORM_DIGEST_NAME = "terraform-modules.sha256"

# Files a non-planned example must have. A planned example is exempt from this
# and nothing else.
REQUIRED_FILES = (
    "README.md",
    "example.yaml",
)
REQUIRED_DIRS_BY_DELIVERABLE = {
    "lambda-zip": ("src", "tests", "terraform", "cloudformation"),
    "container-image": ("src", "tests"),
    "script": ("src",),
    "terraform-module": ("terraform",),
    "helm-chart": ("chart",),
}


class CfnLoader(yaml.SafeLoader):
    """SafeLoader that tolerates CloudFormation's short-form intrinsics.

    A plain SafeLoader dies on `!Ref` with "could not determine a constructor".
    The values are turned back into the `{"Ref": ...}` long form so the rule
    checks below can walk one consistent shape.
    """


def _construct_intrinsic(loader: CfnLoader, tag_suffix: str, node: yaml.Node) -> Any:
    key = f"Fn::{tag_suffix}" if tag_suffix not in {"Ref", "Condition"} else tag_suffix
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
        if tag_suffix == "GetAtt" and isinstance(value, str):
            value = value.split(".")
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node, deep=True)
    else:
        raise yaml.constructor.ConstructorError(
            None, None, f"unsupported node type for !{tag_suffix}", node.start_mark
        )
    return {key: value}


CfnLoader.add_multi_constructor("!", _construct_intrinsic)


@dataclass
class Report:
    failures: list[str] = field(default_factory=list)

    def fail(self, where: str, message: str) -> None:
        self.failures.append(f"{where}: {message}")

    @property
    def ok(self) -> bool:
        return not self.failures


def load_yaml(path: Path, *, cfn: bool = False) -> Any:
    with path.open(encoding="utf-8") as handle:
        return yaml.load(handle, Loader=CfnLoader if cfn else yaml.SafeLoader)  # noqa: S506


def walk(node: Any) -> Any:
    """Yield every mapping and list nested anywhere in a parsed template."""
    yield node
    if isinstance(node, dict):
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def resources_of_type(template: dict[str, Any], type_name: str) -> dict[str, dict[str, Any]]:
    resources = template.get("Resources") or {}
    return {
        name: body
        for name, body in resources.items()
        if isinstance(body, dict) and body.get("Type") == type_name
    }


# --- Terraform -----------------------------------------------------------------

# Deliberately a regex rather than an HCL parser. A parser is a dependency for
# one field, and the shape being matched is fixed by this repo's own convention.
# If this ever fails to find the default, the error below says exactly which
# block to look at rather than silently passing.
_TF_VARIABLE_BLOCK = re.compile(
    r'variable\s+"(?P<name>[a-z0-9_]+)"\s*\{(?P<body>.*?)\n\}', re.DOTALL
)
_TF_DEFAULT = re.compile(r'^\s*default\s*=\s*"(?P<value>[^"]*)"\s*$', re.MULTILINE)


def terraform_variable_default(terraform_dir: Path, variable: str) -> str | None:
    """The string default of one Terraform variable, or None if not found."""
    for tf_file in sorted(terraform_dir.glob("*.tf")):
        for match in _TF_VARIABLE_BLOCK.finditer(tf_file.read_text(encoding="utf-8")):
            if match.group("name") != variable:
                continue
            default = _TF_DEFAULT.search(match.group("body"))
            return default.group("value") if default else None
    return None


# --- Manifest checks -----------------------------------------------------------


def check_manifest(example_dir: Path, validator: Draft202012Validator, report: Report) -> Any:
    where = f"examples/{example_dir.name}/example.yaml"
    manifest_path = example_dir / "example.yaml"
    if not manifest_path.is_file():
        report.fail(f"examples/{example_dir.name}", "example.yaml is missing")
        return None

    try:
        manifest = load_yaml(manifest_path)
    except yaml.YAMLError as exc:
        report.fail(where, f"is not valid YAML: {exc}")
        return None

    # An empty file parses to None, and a list parses to a list. Both would
    # crash on manifest.get() below rather than reporting a useful failure.
    if not isinstance(manifest, dict):
        report.fail(where, "does not parse to a mapping; it should be a YAML object")
        return None

    for error in sorted(validator.iter_errors(manifest), key=lambda e: list(e.path)):
        location = "/".join(str(part) for part in error.path) or "(root)"
        report.fail(where, f"{location}: {error.message}")

    if manifest.get("name") != example_dir.name:
        report.fail(
            where,
            f"name is {manifest.get('name')!r} but the directory is {example_dir.name!r}; "
            f"they must match because the name is also the release tag and the CI matrix key",
        )

    release = manifest.get("release") or {}
    if release and release.get("component") != manifest.get("name"):
        report.fail(
            where,
            f"release.component is {release.get('component')!r} but must equal name "
            f"{manifest.get('name')!r}, because it is also the required commit scope",
        )

    return manifest


def check_file_set(example_dir: Path, manifest: dict[str, Any], report: Report) -> None:
    where = f"examples/{example_dir.name}"
    if manifest.get("status") == "planned":
        return

    for name in REQUIRED_FILES:
        if not (example_dir / name).is_file():
            report.fail(where, f"{name} is missing (only status: planned is exempt)")

    deliverable = manifest.get("deliverable", "")
    for name in REQUIRED_DIRS_BY_DELIVERABLE.get(deliverable, ()):
        directory = example_dir / name
        if not directory.is_dir():
            report.fail(where, f"{name}/ is missing, required for deliverable {deliverable!r}")
        elif not any(path.is_file() for path in directory.rglob("*")):
            # An empty directory exists locally and does NOT exist in a fresh
            # checkout, because git cannot store one. Checking only is_dir()
            # passes on the author's machine and fails in CI.
            report.fail(
                where,
                f"{name}/ is empty, so it will not exist in a checkout - git cannot "
                f"store an empty directory. Put something in it or drop it.",
            )

    if manifest.get("platform") == "aws" and deliverable == "lambda-zip":
        for key in ("terraform", "cloudformation"):
            configured = (manifest.get("iac") or {}).get(key)
            if not configured:
                report.fail(where, f"iac.{key} is not set; both IaC paths are required")
            elif not (example_dir / configured).exists():
                report.fail(where, f"iac.{key} points at {configured!r}, which does not exist")


# Every example README must carry these headings, in this order. The point is not
# tidiness: these examples are sent to customers, and a customer who has read one
# should find the next in the same shape.
#
# The two that get forgotten and matter most are "Check it worked" and
# "Troubleshooting". A reference example that deploys and then leaves the reader
# guessing whether data is arriving has not finished the job.
REQUIRED_README_HEADINGS = (
    "## What you need before you start",
    "## What this creates in your AWS account",
    "## Deploy it",
    "## Check it worked",
    "## Configuration",
    "## What it costs",
    "## Troubleshooting",
    "## Limitations",
    # Last on purpose. A customer who wants to deploy should not have to read
    # past the design argument to find the instructions.
    "## How it works",
)

# A relative link that climbs out of the example directory is DEAD in the
# delivered artefact. `just package` copies exactly one README into the bundle,
# beside lambda.zip, terraform/ and cloudformation/ - so `../../docs/x.md`
# resolves to nothing on the customer's disk. It still works in the repository,
# which is precisely why it goes unnoticed.
#
# Use an absolute https:// link to the published repository, or inline the
# content. Links to files that DO ship alongside the README (./terraform/,
# ./dashboards/) are fine.
# Every markdown link target, so each one can be normalised before judging it.
# Matching a leading `../` directly was not enough: `./../../docs/x.md` and
# `<../../docs/x.md>` both escape and neither starts with `../`.
_MARKDOWN_LINK = re.compile(
    r"\]\(\s*(?:<([^<>\n]+)>|((?:[^()\s]|\([^()\s]*\))+))"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?\s*\)"
)
_MARKDOWN_REF_DEF = re.compile(
    r"^ {0,3}\[(?!\^)((?:[^\[\]\\\n]|\\.)+)\]:[ \t]*(?:\n[ \t]*)?"
    r"(?:<([^<>\n]+)>|([^\s<>]+))(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?[ \t]*$",
    re.MULTILINE,
)
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_BLANK_LINE_BREAK = re.compile(r"\n[ \t]*\n")


def _strip_fenced_code_blocks(text: str) -> str:
    """Blank out fenced code block lines so code examples are not parsed as links."""
    kept: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        if fence_char is None:
            match = _FENCE_OPEN.match(line)
            if match is not None:
                marker, info = match.group(1), match.group(2)
                # CommonMark: a backtick fence's info string cannot contain backticks.
                if marker[0] == "~" or "`" not in info:
                    fence_char = marker[0]
                    fence_len = len(marker)
                    kept.append("")
                    continue
            kept.append(line)
        else:
            if re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                fence_char = None
            kept.append("")
    return "\n".join(kept)


def _strip_inline_code_spans(text: str) -> str:
    """Replace CommonMark inline backtick code spans with spaces."""
    parts: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "`":
            next_bt = text.find("`", i)
            if next_bt == -1:
                parts.append(text[i:])
                break
            parts.append(text[i:next_bt])
            i = next_bt
            continue

        # Backslash-escaped backtick is literal text, not a code span opener.
        backslashes = 0
        pos = i - 1
        while pos >= 0 and text[pos] == "\\":
            backslashes += 1
            pos -= 1
        if backslashes % 2 == 1:
            parts.append("`")
            i += 1
            continue

        k = 1
        while i + k < n and text[i + k] == "`":
            k += 1

        j = i + k
        closing_end: int | None = None
        while j < n:
            if text[j] == "\n" and _BLANK_LINE_BREAK.match(text, j) is not None:
                break
            if text[j] == "`":
                run = 1
                while j + run < n and text[j + run] == "`":
                    run += 1
                if run == k:
                    closing_end = j + run
                    break
                j += run
            else:
                j += 1

        if closing_end is not None:
            parts.append(" ")
            i = closing_end
        else:
            parts.append(text[i : i + k])
            i += k
    return "".join(parts)


def _iter_markdown_link_targets(text: str) -> list[str]:
    """Extract inline and reference-style link targets outside code blocks and spans."""
    stripped = _strip_inline_code_spans(_strip_fenced_code_blocks(text))
    targets: list[str] = []
    for match in _MARKDOWN_LINK.finditer(stripped):
        target = match.group(1) or match.group(2)
        if target:
            targets.append(target)
    for match in _MARKDOWN_REF_DEF.finditer(stripped):
        if not match.group(1).strip():
            continue
        target = match.group(2) or match.group(3)
        if target:
            targets.append(target)
    return targets


def _normalized_relative_link_path(target: str) -> str | None:
    """Normalised relative path for a markdown link, or None for URLs/anchors."""
    if "://" in target or target.startswith(("#", "mailto:", "/")):
        return None
    path = target.split("#", 1)[0].split("?", 1)[0]
    if not path:
        return None
    return posixpath.normpath(path)


def _escapes_example_directory(target: str) -> bool:
    """True when a markdown link target resolves outside the example directory.

    Absolute URLs and in-page anchors are fine. Everything else is resolved
    relative to the README's own directory, which is where it sits in the
    released bundle.
    """
    norm = _normalized_relative_link_path(target)
    return norm is not None and (norm == ".." or norm.startswith("../"))


_TF_OUTPUT = re.compile(r'^output\s+"([a-z0-9_]+)"', re.MULTILINE)
_README_OUTPUT_REF = re.compile(r"output\s+-raw\s+([a-z0-9_]+)")


def check_readme(example_dir: Path, manifest: dict[str, Any], report: Report) -> None:
    """Check the example README is structured and self-contained."""
    where = f"examples/{example_dir.name}/README.md"
    readme = example_dir / "README.md"
    if not readme.is_file():
        return  # check_file_set already reported it
    text = readme.read_text(encoding="utf-8")

    if manifest.get("status") != "planned":
        found = [line.strip() for line in text.splitlines() if line.startswith("## ")]
        missing = [h for h in REQUIRED_README_HEADINGS if h not in found]
        if missing:
            report.fail(
                where,
                "missing required heading(s): "
                + ", ".join(repr(h) for h in missing)
                + ". These examples go to customers; the shape is a contract so a "
                "customer who has read one example can navigate the next.",
            )
        ordered = [h for h in found if h in REQUIRED_README_HEADINGS]
        expected = [h for h in REQUIRED_README_HEADINGS if h in found]
        if ordered != expected:
            report.fail(where, f"headings are out of order: {ordered} != {expected}")

    # A README that tells a customer to run `terraform output -raw <name>` for an
    # output the module does not declare wastes their time on an error message
    # that looks like their mistake. Both READMEs referenced a `dlq_arn` that did
    # not exist.
    declared = set()
    for outputs in (example_dir / "terraform").glob("*.tf"):
        declared |= set(_TF_OUTPUT.findall(outputs.read_text(encoding="utf-8")))
    for name in sorted(set(_README_OUTPUT_REF.findall(text))):
        if name not in declared:
            report.fail(
                where,
                f"references `terraform output -raw {name}`, which the example's "
                f"terraform/ does not declare. Declared: {sorted(declared) or 'none'}",
            )

    packaged = (
        package_example.packaged_bundle_paths(example_dir, manifest)
        if manifest.get("status") != "planned"
        else None
    )
    for target in _iter_markdown_link_targets(text):
        norm = _normalized_relative_link_path(target)
        if norm is None:
            continue
        if norm == ".." or norm.startswith("../"):
            report.fail(
                where,
                f"link {target!r} climbs out of the example directory, so it is "
                f"broken in the released zip - that bundle holds one README and no "
                f"docs/. Use an https:// link to the published repository, or inline it.",
            )
            continue
        if packaged is not None and norm not in packaged:
            report.fail(
                where,
                f"link {target!r} resolves to {norm!r}, which is not in the "
                f"packaged release zip. Ship the file in the bundle, use an https:// "
                f"link to the published repository, or drop the link.",
            )


# The root README's example table claims the manifests are the source of truth.
# It said `adobe-aem` was `planned` for as long as it took someone to notice, so
# the claim is now checked rather than asserted. Only name, runtime and status are
# compared: the prose column is meant to read better than a manifest summary.
_ROOT_TABLE_ROW = re.compile(
    r"^\|\s*\[`(?P<name>[a-z0-9-]+)`\]\(examples/(?P=name)\)\s*\|"
    r"[^|]*\|\s*`(?P<runtime>[^`]+)`\s*\|\s*(?P<status>[a-z]+)\s*\|",
    re.MULTILINE,
)


def check_root_readme(report: Report) -> None:
    """The root README's example table must agree with every example.yaml."""
    where = "README.md"
    readme = REPO_ROOT / "README.md"
    if not readme.is_file():
        report.fail(where, "the repository has no root README.md")
        return

    listed = {
        m.group("name"): (m.group("runtime"), m.group("status"))
        for m in _ROOT_TABLE_ROW.finditer(readme.read_text(encoding="utf-8"))
    }
    actual: dict[str, tuple[str, str]] = {}
    for example_dir in discover_examples():
        try:
            manifest = load_yaml(example_dir / "example.yaml")
        except yaml.YAMLError as exc:
            # check_manifest reports this properly, but it runs later - so
            # without this the whole checker dies on a traceback here first.
            report.fail(f"examples/{example_dir.name}/example.yaml", f"is not valid YAML: {exc}")
            continue
        if not isinstance(manifest, dict):
            continue
        runtime = (manifest.get("runtime") or {}).get("identifier", "")
        actual[example_dir.name] = (runtime, str(manifest.get("status", "")))

    for name in sorted(set(actual) - set(listed)):
        report.fail(where, f"the example table is missing {name!r}")
    for name in sorted(set(listed) - set(actual)):
        report.fail(where, f"the example table lists {name!r}, which is not an example")
    for name in sorted(set(listed) & set(actual)):
        if listed[name] != actual[name]:
            report.fail(
                where,
                f"{name}: table says runtime/status {listed[name]}, "
                f"example.yaml says {actual[name]}",
            )


def check_runtime_agreement(
    example_dir: Path, manifest: dict[str, Any], conformance: dict[str, Any], report: Report
) -> None:
    """The runtime and architecture must match across manifest, Terraform and CFN.

    This is the whole point of pinning the runtime in one place. A bump applied
    to the manifest but not the Terraform deploys the old runtime and nothing
    complains.
    """
    where = f"examples/{example_dir.name}"
    runtime = manifest.get("runtime") or {}
    declared = runtime.get("identifier")
    if declared is None:
        return
    declared_arch = runtime.get("architecture")

    ga = conformance["runtimes"]["ga"]
    preview = conformance["runtimes"]["preview"]
    if declared not in ga:
        hint = (
            " (that is a preview runtime, which is never the default)"
            if declared in preview
            else ""
        )
        report.fail(
            where,
            f"runtime.identifier {declared!r} is not a GA runtime in "
            f"common/cloudformation/conformance.yaml{hint}",
        )

    # A planned example has no IaC yet, so there is nothing to agree with. The
    # identifier itself is still checked above, so a planned example cannot
    # declare a runtime that has already been deprecated.
    if manifest.get("status") == "planned":
        return

    tf_dir = example_dir / ((manifest.get("iac") or {}).get("terraform") or "terraform")
    if tf_dir.is_dir():
        tf_default = terraform_variable_default(tf_dir, "runtime")
        if tf_default is None:
            report.fail(
                where,
                f'{tf_dir.name}/ has no variable "runtime" with a string default; '
                f"the runtime must be a variable, never hardcoded",
            )
        elif tf_default != declared:
            report.fail(
                where,
                f'terraform variable "runtime" defaults to {tf_default!r} but '
                f"example.yaml says {declared!r}",
            )

        if declared_arch is not None:
            tf_arch = terraform_variable_default(tf_dir, "architecture")
            if tf_arch is not None and tf_arch != declared_arch:
                report.fail(
                    where,
                    f'terraform variable "architecture" defaults to {tf_arch!r} but '
                    f"example.yaml says {declared_arch!r}",
                )

    cfn_path = example_dir / ((manifest.get("iac") or {}).get("cloudformation") or "")
    if cfn_path.is_file():
        template = load_yaml(cfn_path, cfn=True)
        parameters = template.get("Parameters") or {}
        parameter = parameters.get("LambdaRuntime") or {}
        cfn_default = parameter.get("Default")
        if cfn_default != declared:
            report.fail(
                where,
                f"CloudFormation parameter LambdaRuntime defaults to {cfn_default!r} "
                f"but example.yaml says {declared!r}",
            )

        if declared_arch is not None:
            arch_param = parameters.get("Architecture")
            if isinstance(arch_param, dict):
                cfn_arch = arch_param.get("Default")
                if cfn_arch != declared_arch:
                    report.fail(
                        where,
                        f"CloudFormation parameter Architecture defaults to {cfn_arch!r} "
                        f"but example.yaml says {declared_arch!r}",
                    )
            else:
                for fn_name, fn_body in resources_of_type(
                    template, "AWS::Lambda::Function"
                ).items():
                    arches = (fn_body.get("Properties") or {}).get("Architectures")
                    if (
                        isinstance(arches, list)
                        and all(isinstance(item, str) for item in arches)
                        and arches != [declared_arch]
                    ):
                        report.fail(
                            where,
                            f"CloudFormation function {fn_name} Architectures is {arches!r} "
                            f"but example.yaml says {declared_arch!r}",
                        )


# --- CloudFormation conformance ------------------------------------------------


def _template_destinations(path: Path) -> list[str]:
    """Destinations the template's example writes to, from its example.yaml.

    The shared reference templates under common/ are Loki shippers.
    """
    manifest_path = path.parent.parent / "example.yaml"
    if not manifest_path.is_file():
        return ["grafana-cloud-loki"]
    try:
        manifest = load_yaml(manifest_path)
    except yaml.YAMLError:
        return []  # check_manifest reports the parse failure
    destinations = manifest.get("destinations") if isinstance(manifest, dict) else None
    return [str(d) for d in destinations] if isinstance(destinations, list) else []


def check_template(
    path: Path,
    conformance: dict[str, Any],
    report: Report,
    destinations: list[str] | None = None,
) -> None:
    try:
        where = str(path.relative_to(REPO_ROOT))
    except ValueError:
        where = str(path)
    try:
        template = load_yaml(path, cfn=True)
    except yaml.YAMLError as exc:
        report.fail(where, f"is not valid YAML: {exc}")
        return
    if not isinstance(template, dict):
        report.fail(where, "does not parse to a mapping")
        return

    parameters: dict[str, Any] = template.get("Parameters") or {}
    outputs: dict[str, Any] = template.get("Outputs") or {}
    resources: dict[str, Any] = template.get("Resources") or {}
    present_types = {body.get("Type") for body in resources.values() if isinstance(body, dict)}

    for name in conformance["required_parameters"]:
        if name not in parameters:
            report.fail(where, f"parameter {name} is required by conformance.yaml")

    by_destination: dict[str, list[str]] = (
        conformance.get("required_parameters_by_destination") or {}
    )
    for destination in destinations or []:
        for name in by_destination.get(destination, []):
            if name not in parameters:
                report.fail(
                    where,
                    f"parameter {name} is required by conformance.yaml "
                    f"for destination {destination}",
                )

    for name in conformance["required_outputs"]:
        if name not in outputs:
            report.fail(where, f"output {name} is required by conformance.yaml")

    for type_name in conformance["required_resource_types"]:
        if type_name not in present_types:
            report.fail(where, f"no {type_name} resource; conformance.yaml requires one")

    _check_secret_defaults(where, parameters, conformance, report)
    _check_runtime_parameter(where, parameters, conformance, report)
    _check_preview_gate(where, template, parameters, present_types, conformance, report)
    _check_log_retention(where, parameters, resources, conformance, report)
    _check_partial_batch_failure(where, template, present_types, report)
    _check_dead_letter_queue(where, template, present_types, report)
    _check_iam_wildcards(where, template, report)
    _check_environment_secrets(where, template, conformance, report)
    if "EventBridgePrerequisite" in outputs and path.is_relative_to(EXAMPLES_DIR):
        _check_eventbridge_prerequisite_guides(path.parent.parent, report)


def _check_eventbridge_prerequisite_guides(example_dir: Path, report: Report) -> None:
    """Tell users to enable bucket delivery before they try to verify the stack."""
    for guide in (
        example_dir / "README.md",
        REPO_ROOT / "docs" / "examples" / f"{example_dir.name}.md",
    ):
        text = guide.read_text(encoding="utf-8") if guide.is_file() else ""
        before = re.split(r"^## Check it worked[ \t]*$", text, maxsplit=1, flags=re.MULTILINE)
        if len(before) != 2 or not re.search(r"\bEventBridgePrerequisite\b", before[0]):
            report.fail(
                str(guide.relative_to(REPO_ROOT)),
                "must document the CloudFormation output EventBridgePrerequisite "
                "before 'Check it worked'",
            )


def _check_secret_defaults(
    where: str, parameters: dict[str, Any], conformance: dict[str, Any], report: Report
) -> None:
    patterns = [re.compile(p) for p in conformance["secret_parameter_patterns"]]
    for name, spec in parameters.items():
        if not isinstance(spec, dict):
            continue
        if not any(pattern.search(name) for pattern in patterns):
            continue
        default = spec.get("Default")
        if default not in (None, ""):
            report.fail(
                where,
                f"parameter {name} looks like a credential and has a non-empty default. "
                f"A default credential is either a real one committed by accident, or a "
                f"placeholder that deploys and then 401s at runtime.",
            )


def _check_runtime_parameter(
    where: str, parameters: dict[str, Any], conformance: dict[str, Any], report: Report
) -> None:
    rule = conformance["rules"]["runtime_parameter"]
    spec = parameters.get(rule["parameter"])
    if not isinstance(spec, dict):
        return

    allowed = spec.get("AllowedValues")
    if rule["require_allowed_values"] and not allowed:
        report.fail(
            where,
            f"{rule['parameter']} has no AllowedValues. A free-text runtime lets a typo "
            f"through to a stack failure with an opaque message.",
        )
        return

    ga = conformance["runtimes"]["ga"]
    preview = conformance["runtimes"]["preview"]
    known = set(ga) | set(preview)
    for value in allowed or []:
        if value not in known:
            report.fail(
                where,
                f"{rule['parameter']} offers {value!r}, which is not listed under "
                f"runtimes in conformance.yaml",
            )

    default = spec.get("Default")
    if rule["default_must_be_ga"] and default not in ga:
        report.fail(
            where,
            f"{rule['parameter']} defaults to {default!r}, which is not a GA runtime. "
            f"A preview runtime has no SLA and no support, so it is never the default.",
        )


def _check_preview_gate(
    where: str,
    template: dict[str, Any],
    parameters: dict[str, Any],
    present_types: set[Any],
    conformance: dict[str, Any],
    report: Report,
) -> None:
    rule = conformance["rules"]["preview_runtime_gate"]
    offered = set((parameters.get("LambdaRuntime") or {}).get("AllowedValues") or [])
    if not offered & set(conformance["runtimes"]["preview"]):
        return

    gate = rule["requires_parameter"]
    if gate not in parameters:
        report.fail(
            where, f"offers a preview runtime but has no {gate} parameter to gate it behind"
        )
        return

    conditions = template.get("Conditions") or {}
    references_gate = any(
        isinstance(node, dict) and node.get("Ref") == gate
        for condition in conditions.values()
        for node in walk(condition)
    )
    if not references_gate:
        report.fail(where, f"no Condition references {gate}, so the gate does nothing")

    if rule["requires_resource_type"] not in present_types:
        report.fail(
            where,
            f"has no {rule['requires_resource_type']} guard, so selecting a preview "
            f"runtime without {gate} would deploy rather than fail",
        )


def _check_log_retention(
    where: str,
    parameters: dict[str, Any],
    resources: dict[str, Any],
    conformance: dict[str, Any],
    report: Report,
) -> None:
    rule = conformance["rules"]["log_retention"]
    spec = parameters.get(rule["parameter"])
    if isinstance(spec, dict):
        allowed = spec.get("AllowedValues")
        if rule["require_allowed_values"] and not allowed:
            report.fail(where, f"{rule['parameter']} has no AllowedValues")
        if allowed and rule["forbid_allowed_value"] in allowed:
            report.fail(
                where,
                f"{rule['parameter']} allows {rule['forbid_allowed_value']} (never expire), "
                f"which is a slow-growing bill nobody notices",
            )

    for name, body in resources.items():
        if not isinstance(body, dict) or body.get("Type") != "AWS::Logs::LogGroup":
            continue
        if "RetentionInDays" not in (body.get("Properties") or {}):
            report.fail(where, f"log group {name} has no RetentionInDays, so it never expires")


def _check_partial_batch_failure(
    where: str, template: dict[str, Any], present_types: set[Any], report: Report
) -> None:
    if "AWS::Lambda::EventSourceMapping" not in present_types:
        return
    for name, body in resources_of_type(template, "AWS::Lambda::EventSourceMapping").items():
        response_types = (body.get("Properties") or {}).get("FunctionResponseTypes") or []
        if "ReportBatchItemFailures" not in response_types:
            report.fail(
                where,
                f"event source mapping {name} does not declare ReportBatchItemFailures. "
                f"Without it Lambda ignores the handler's batchItemFailures response and "
                f"redelivers the whole batch, duplicating every line already shipped.",
            )


def _check_dead_letter_queue(
    where: str, template: dict[str, Any], present_types: set[Any], report: Report
) -> None:
    if "AWS::SQS::Queue" not in present_types:
        return
    queues = resources_of_type(template, "AWS::SQS::Queue")
    if not any("RedrivePolicy" in (body.get("Properties") or {}) for body in queues.values()):
        report.fail(
            where,
            "creates an SQS queue with no RedrivePolicy on any of them, so a repeatedly "
            "failing message is retried forever or dropped rather than landing in a DLQ",
        )


def _check_iam_wildcards(where: str, template: dict[str, Any], report: Report) -> None:
    for node in walk(template):
        if not isinstance(node, dict):
            continue
        if "Effect" not in node or node.get("Effect") != "Allow":
            continue
        for key in ("Resource", "Action"):
            value = node.get(key)
            values = value if isinstance(value, list) else [value]
            if "*" in values:
                report.fail(
                    where,
                    f'an IAM statement has {key}: "*". A reference example gets copied '
                    f"into production by someone who trusted it; scope it.",
                )


def _check_environment_secrets(
    where: str, template: dict[str, Any], conformance: dict[str, Any], report: Report
) -> None:
    patterns = [
        re.compile(p)
        for p in conformance["rules"]["no_credentials_in_environment"][
            "forbid_environment_variable_patterns"
        ]
    ]
    for name, body in resources_of_type(template, "AWS::Lambda::Function").items():
        variables = ((body.get("Properties") or {}).get("Environment") or {}).get("Variables") or {}
        for key in variables:
            if any(pattern.search(key) for pattern in patterns):
                report.fail(
                    where,
                    f"function {name} sets environment variable {key}, which names a "
                    f"credential. Environment variables are readable by anyone with "
                    f"lambda:GetFunctionConfiguration; pass a Secrets Manager id instead.",
                )


# --- Entry points --------------------------------------------------------------


def check_release_lockfiles(config: dict[str, Any], repo_root: Path, report: Report) -> None:
    """Each package's release must also bump its entry in the workspace lock file.

    release-please updates a package's own manifest but not uv.lock or the root
    package-lock.json, which both record every workspace member's version. The
    uv.lock jsonpath matches `name.value` and stops at `version`, not
    `version.value`: release-please's TOML parser wraps each value in an object,
    and this is the only form that both finds and rewrites the entry
    (googleapis/release-please#2455).
    """
    npm_lock_path = repo_root / "package-lock.json"
    npm_lock = (
        json.loads(npm_lock_path.read_text(encoding="utf-8")) if npm_lock_path.is_file() else {}
    )

    for path, package in sorted(config.get("packages", {}).items()):
        where = f"release-please-config.json: {path}"
        extra_files = [e for e in package.get("extra-files", []) if isinstance(e, dict)]
        release_type = package.get("release-type")

        if release_type == "python":
            pyproject = repo_root / path / "pyproject.toml"
            name = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["name"]
            expected = {
                "type": "toml",
                "path": "/uv.lock",
                "jsonpath": f"$.package[?(@.name.value=='{name}')].version",
            }
        elif release_type == "node" and path in npm_lock.get("packages", {}):
            expected = {
                "type": "json",
                "path": "/package-lock.json",
                "jsonpath": f"$.packages['{path}'].version",
            }
        else:
            continue

        if expected not in extra_files:
            report.fail(
                where,
                f"extra-files needs {json.dumps(expected)}, or every release leaves "
                f"{expected['path'].lstrip('/')} recording the old version",
            )


def _example_imports_symbol(src_dir: Path, suffixes: tuple[str, ...], symbol: str) -> bool:
    if not src_dir.is_dir():
        return False
    for path in sorted(src_dir.rglob("*")):
        if (
            path.is_file()
            and path.suffix in suffixes
            and symbol in path.read_text(encoding="utf-8")
        ):
            return True
    return False


def _check_common_consumer(
    *,
    example_name: str,
    pkg_key: str,
    package_name: str,
    component: str,
    manifest_file: str,
    dep: tuple[str, tuple[int, int, int] | None] | None,
    current_common_version: str,
    packages: dict[str, Any],
    manifest_versions: dict[str, Any],
    report: Report,
) -> None:
    pkg = packages.get(pkg_key)
    if not isinstance(pkg, dict) or pkg.get("component") != example_name:
        report.fail(
            pkg_key,
            f"vendors {package_name} so release-please-config.json must "
            f"register {pkg_key!r} with component {example_name!r}",
        )
    if pkg_key not in manifest_versions:
        report.fail(
            ".release-please-manifest.json",
            f"must track {pkg_key!r} because it vendors {package_name}",
        )
    if dep is None or dep[1] is None:
        report.fail(
            f"{pkg_key}/{manifest_file}",
            f"must declare `{package_name}>=X.Y.Z` so {component} releases fan out to this example",
        )
        return
    common_ver = fanout_common_release.parse_semver(current_common_version)
    if common_ver is not None and dep[1] > common_ver:
        report.fail(
            f"{pkg_key}/{manifest_file}",
            f"requires {package_name}>={'.'.join(map(str, dep[1]))}, "
            f"which exceeds {component} version {current_common_version}",
        )


def check_common_release_coupling(config: dict[str, Any], repo_root: Path, report: Report) -> None:
    """Every example vendoring a shared library must declare a release floor.

    `release-please` splits commits by package path, so a release of
    `common/python` or `common/nodejs` triggers example releases only because
    `release.yml` fans out the released version into each consumer's manifest.
    """
    packages = config.get("packages", {})
    manifest_path = repo_root / ".release-please-manifest.json"
    if not manifest_path.is_file():
        report.fail(".release-please-manifest.json", "is missing")
        return
    manifest_versions = json.loads(manifest_path.read_text(encoding="utf-8"))

    common_versions = fanout_common_release.common_library_versions(repo_root)
    for lib in fanout_common_release.COMMON_LIBRARIES:
        where = f"release-please-config.json: {lib.repo_path}"
        pkg = packages.get(lib.repo_path)
        if not isinstance(pkg, dict) or pkg.get("component") != lib.component:
            report.fail(where, f"must declare component {lib.component!r} for release fan-out")
        if lib.repo_path not in manifest_versions:
            report.fail(
                ".release-please-manifest.json",
                f"must track shared library {lib.repo_path!r}",
            )

    for example_dir in discover_examples():
        example_manifest_path = example_dir / "example.yaml"
        if not example_manifest_path.is_file():
            continue
        example_manifest = load_yaml(example_manifest_path)
        if not isinstance(example_manifest, dict) or example_manifest.get("status") == "planned":
            continue

        pkg_key = f"examples/{example_dir.name}"
        runtime = str((example_manifest.get("runtime") or {}).get("identifier", ""))
        deliverable = str(example_manifest.get("deliverable", ""))
        src_dir = example_dir / "src"

        pyproject_path = example_dir / "pyproject.toml"
        pyproject = (
            tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
            if pyproject_path.is_file()
            else {}
        )
        py_deps = [str(d) for d in pyproject.get("project", {}).get("dependencies", [])]
        py_dep = fanout_common_release.parse_python_dependency(py_deps, "grafana-cloud-common")
        if (
            (deliverable == "lambda-zip" and runtime.startswith("python"))
            or _example_imports_symbol(src_dir, (".py",), "grafana_cloud_common")
            or py_dep is not None
        ):
            _check_common_consumer(
                example_name=example_dir.name,
                pkg_key=pkg_key,
                package_name="grafana-cloud-common",
                component="common-python",
                manifest_file="pyproject.toml",
                dep=py_dep,
                current_common_version=common_versions["common-python"],
                packages=packages,
                manifest_versions=manifest_versions,
                report=report,
            )

        pkg_json_path = example_dir / "package.json"
        pkg_json = (
            json.loads(pkg_json_path.read_text(encoding="utf-8")) if pkg_json_path.is_file() else {}
        )
        js_deps = pkg_json.get("dependencies", {}) if isinstance(pkg_json, dict) else {}
        js_dep = (
            fanout_common_release.parse_node_dependency(js_deps, "@grafana-cloud/common")
            if isinstance(js_deps, dict)
            else None
        )
        if (
            _example_imports_symbol(src_dir, (".ts", ".js", ".mjs"), "@grafana-cloud/common")
            or js_dep is not None
        ):
            _check_common_consumer(
                example_name=example_dir.name,
                pkg_key=pkg_key,
                package_name="@grafana-cloud/common",
                component="common-nodejs",
                manifest_file="package.json",
                dep=js_dep,
                current_common_version=common_versions["common-nodejs"],
                packages=packages,
                manifest_versions=manifest_versions,
                report=report,
            )


def check_terraform_digest(
    example_dir: Path, manifest: dict[str, Any], report: Report, *, update: bool
) -> None:
    if manifest.get("status") == "planned":
        return
    marker = example_dir / TERRAFORM_DIGEST_NAME
    where = f"examples/{example_dir.name}/{marker.name}"
    terraform_dir = example_dir / ((manifest.get("iac") or {}).get("terraform") or "terraform")
    try:
        digest = package_example.shared_terraform_digest(
            terraform_dir, REPO_ROOT / "common" / "terraform" / "modules"
        )
    except package_example.PackagingError as exc:
        report.fail(where, str(exc))
        return

    expected = f"{digest}\n".encode("ascii") if digest else None
    recorded = marker.read_bytes() if marker.is_file() else None
    if recorded == expected:
        return
    if not update:
        report.fail(
            where,
            "shared Terraform module digest is missing or stale; run `just terraform-digests`",
        )
    elif expected is None:
        marker.unlink()
        print(f"Removed {where}")
    else:
        marker.write_bytes(expected)
        print(f"Updated {where}")


def discover_examples() -> list[Path]:
    if not EXAMPLES_DIR.is_dir():
        return []
    return sorted(p for p in EXAMPLES_DIR.iterdir() if p.is_dir() and not p.name.startswith("."))


def print_listing() -> int:
    rows: list[tuple[str, str, str, str]] = []
    for example_dir in discover_examples():
        manifest_path = example_dir / "example.yaml"
        if not manifest_path.is_file():
            rows.append((example_dir.name, "(no manifest)", "-", "-"))
            continue
        manifest = load_yaml(manifest_path) or {}
        rows.append(
            (
                str(manifest.get("name", example_dir.name)),
                str(manifest.get("status", "?")),
                str((manifest.get("runtime") or {}).get("identifier", "-")),
                str(manifest.get("title", "")),
            )
        )

    if not rows:
        print("No examples yet. `just new-example <name>` creates one.")
        return 0

    widths = [max(len(row[index]) for row in rows) for index in range(3)]
    header = ("EXAMPLE", "STATUS", "RUNTIME", "TITLE")
    widths = [max(widths[index], len(header[index])) for index in range(3)]
    print(
        f"{header[0]:<{widths[0]}}  {header[1]:<{widths[1]}}  {header[2]:<{widths[2]}}  {header[3]}"
    )
    for row in rows:
        print(f"{row[0]:<{widths[0]}}  {row[1]:<{widths[1]}}  {row[2]:<{widths[2]}}  {row[3]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="print the example table and exit")
    mode.add_argument(
        "--cloudformation-only",
        action="store_true",
        help="check only the CloudFormation conformance rules",
    )
    mode.add_argument(
        "--update-terraform-digests",
        action="store_true",
        help="refresh the shared Terraform module digests in example directories",
    )
    args = parser.parse_args(argv)

    if args.list:
        return print_listing()

    report = Report()
    templates: list[Path] = []
    conformance: dict[str, Any] = {}
    if not args.update_terraform_digests:
        conformance = load_yaml(CONFORMANCE_PATH)
        templates = sorted(
            [
                *(REPO_ROOT / "common" / "cloudformation" / "templates").glob("*.yaml"),
                *EXAMPLES_DIR.glob("*/cloudformation/*.yaml"),
            ]
        )
        for template_path in templates:
            check_template(
                template_path, conformance, report, _template_destinations(template_path)
            )

    if not args.cloudformation_only:
        if not args.update_terraform_digests:
            release_config = json.loads(RELEASE_CONFIG_PATH.read_text(encoding="utf-8"))
            check_root_readme(report)
            check_release_lockfiles(release_config, REPO_ROOT, report)
            check_common_release_coupling(release_config, REPO_ROOT, report)
        validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
        for example_dir in discover_examples():
            manifest = check_manifest(example_dir, validator, report)
            if manifest is None:
                continue
            check_terraform_digest(
                example_dir, manifest, report, update=args.update_terraform_digests
            )
            if not args.update_terraform_digests:
                check_file_set(example_dir, manifest, report)
                check_readme(example_dir, manifest, report)
                check_runtime_agreement(example_dir, manifest, conformance, report)

    if report.ok:
        if not args.update_terraform_digests:
            scope = "cloudformation templates" if args.cloudformation_only else "examples"
            print(
                f"conformance: {len(templates)} templates, {len(discover_examples())} {scope}: ok"
            )
        return 0

    print(f"conformance: {len(report.failures)} failure(s)\n", file=sys.stderr)
    for failure in report.failures:
        print(f"  {failure}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
