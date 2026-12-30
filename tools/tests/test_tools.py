"""Tests for the build tools.

These carry real logic with real branching - a zip that is not reproducible, a
module source the vendoring silently misses, or a conformance rule that passes a
bad template are all failures nobody would notice until a customer hit them.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import check_conformance as conformance
import fanout_common_release as fanout
import new_example
import package_example as packager

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class TestDeterministicZip:
    def test_two_builds_of_the_same_tree_are_byte_identical(self, tmp_path: Path) -> None:
        """Without this, source_code_hash changes on every build and Terraform
        redeploys unchanged code."""
        source = tmp_path / "src"
        (source / "pkg").mkdir(parents=True)
        (source / "pkg" / "a.py").write_text("print('a')\n")
        (source / "b.txt").write_text("b\n")

        first = tmp_path / "first.zip"
        second = tmp_path / "second.zip"
        packager.write_deterministic_zip(source, first)
        packager.write_deterministic_zip(source, second)

        assert first.read_bytes() == second.read_bytes()

    def test_entries_carry_the_fixed_timestamp(self, tmp_path: Path) -> None:
        source = tmp_path / "src"
        source.mkdir()
        (source / "a.txt").write_text("a\n")
        archive = tmp_path / "out.zip"
        packager.write_deterministic_zip(source, archive)

        with zipfile.ZipFile(archive) as handle:
            assert handle.getinfo("a.txt").date_time == packager.FIXED_TIMESTAMP

    def test_prefix_is_applied_to_every_entry(self, tmp_path: Path) -> None:
        source = tmp_path / "src"
        source.mkdir()
        (source / "a.txt").write_text("a\n")
        archive = tmp_path / "out.zip"
        packager.write_deterministic_zip(source, archive, prefix="bundle-1.0/")

        with zipfile.ZipFile(archive) as handle:
            assert handle.namelist() == ["bundle-1.0/a.txt"]


class TestModuleSourceRewrite:
    @pytest.mark.parametrize(
        ("given", "expected_module"),
        [
            ('  source = "../../../common/terraform/modules/lambda-function"', "lambda-function"),
            ('    source = "../../common/terraform/modules/s3-event-source"', "s3-event-source"),
        ],
    )
    def test_matches_a_relative_shared_module(self, given: str, expected_module: str) -> None:
        match = packager._MODULE_SOURCE.search(given)
        assert match is not None
        assert match.group("module") == expected_module

    @pytest.mark.parametrize(
        "given",
        [
            '      source  = "hashicorp/aws"',
            "  source_code_hash = filebase64sha256(local.zip_path)",
            '  source = "terraform-aws-modules/lambda/aws"',
        ],
    )
    def test_does_not_match_a_provider_or_a_similarly_named_attribute(self, given: str) -> None:
        """`source_code_hash` and required_providers' `source` both start with
        "source"; an earlier version of this check matched both."""
        assert packager._MODULE_SOURCE.search(given) is None

    def test_module_block_scan_finds_only_module_sources(self) -> None:
        body = """
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.80, < 7.0"
    }
  }
}

module "function" {
  source = "./modules/lambda-function"
  name   = "x"
}
"""
        blocks = list(packager._MODULE_BLOCK.finditer(body))
        assert len(blocks) == 1
        found = packager._SOURCE_ATTRIBUTE.search(blocks[0].group("body"))
        assert found is not None
        assert found.group("value") == "./modules/lambda-function"


class TestDistributionName:
    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("boto3==1.43.92", "boto3"),
            ("python-dateutil==2.9.0.post0", "python-dateutil"),
            ("urllib3==2.7.0 ; python_version >= '3.10'", "urllib3"),
            ("boto3[crt]==1.43.92", "boto3"),
        ],
    )
    def test_parses_a_requirements_line(self, line: str, expected: str) -> None:
        assert packager._distribution_name(line) == expected


class TestCfnLoader:
    def test_short_form_intrinsics_become_the_long_form(self, tmp_path: Path) -> None:
        """A plain SafeLoader dies on !Ref, so every conformance rule would be
        unreachable without this."""
        path = tmp_path / "t.yaml"
        path.write_text(
            "Resources:\n"
            "  A:\n"
            "    Type: AWS::IAM::Role\n"
            "    Properties:\n"
            "      Name: !Ref Thing\n"
            "      Arn: !GetAtt Other.Arn\n"
            "      Text: !Sub 'x-${Thing}'\n"
        )
        loaded = conformance.load_yaml(path, cfn=True)
        properties = loaded["Resources"]["A"]["Properties"]
        assert properties["Name"] == {"Ref": "Thing"}
        assert properties["Arn"] == {"Fn::GetAtt": ["Other", "Arn"]}
        assert properties["Text"] == {"Fn::Sub": "x-${Thing}"}


class TestConformanceRules:
    @pytest.fixture
    def rules(self) -> dict[str, Any]:
        loaded: dict[str, Any] = conformance.load_yaml(conformance.CONFORMANCE_PATH)
        return loaded

    @staticmethod
    def _minimal_template(tmp_path: Path, parameters: list[str]) -> Path:
        path = tmp_path / "template.yaml"
        path.write_text(
            "Parameters:\n"
            + "".join(f"  {name}:\n    Type: String\n" for name in parameters)
            + "Resources: {}\n"
        )
        return path

    def test_loki_parameters_are_required_for_a_loki_example(
        self, rules: dict[str, Any], tmp_path: Path
    ) -> None:
        report = conformance.Report()
        path = self._minimal_template(tmp_path, ["CredentialsSecretId"])
        conformance.check_template(path, rules, report, destinations=["grafana-cloud-loki"])
        assert any("GrafanaCloudLokiEndpoint" in f for f in report.failures)

    def test_an_otlp_example_does_not_need_loki_parameters(
        self, rules: dict[str, Any], tmp_path: Path
    ) -> None:
        """Requiring Loki parameters of a metrics-over-OTLP example would force a
        template to declare inputs it never uses."""
        report = conformance.Report()
        path = self._minimal_template(tmp_path, ["GrafanaCloudOtlpEndpoint"])
        conformance.check_template(path, rules, report, destinations=["grafana-cloud-otlp"])
        assert not any("Loki" in f for f in report.failures)

    def test_an_otlp_example_needs_the_otlp_endpoint(
        self, rules: dict[str, Any], tmp_path: Path
    ) -> None:
        report = conformance.Report()
        path = self._minimal_template(tmp_path, [])
        conformance.check_template(path, rules, report, destinations=["grafana-cloud-otlp"])
        assert any("GrafanaCloudOtlpEndpoint" in f for f in report.failures)

    def test_a_credential_parameter_with_a_default_fails(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        conformance._check_secret_defaults(
            "t.yaml", {"GrafanaCloudToken": {"Type": "String", "Default": "glc_abc"}}, rules, report
        )
        assert not report.ok
        assert "looks like a credential" in report.failures[0]

    def test_a_credential_parameter_with_no_default_passes(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        conformance._check_secret_defaults(
            "t.yaml", {"GrafanaCloudToken": {"Type": "String"}}, rules, report
        )
        assert report.ok

    def test_credentials_secret_id_is_not_treated_as_a_secret(self, rules: dict[str, Any]) -> None:
        """It names where the credential lives, not the credential, so it is
        allowed a default."""
        report = conformance.Report()
        conformance._check_secret_defaults(
            "t.yaml",
            {"CredentialsSecretId": {"Type": "String", "Default": "grafana-cloud/loki"}},
            rules,
            report,
        )
        assert report.ok

    def test_a_preview_default_runtime_fails(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        conformance._check_runtime_parameter(
            "t.yaml",
            {
                "LambdaRuntime": {
                    "Default": "nodejs26.x",
                    "AllowedValues": ["python3.15", "nodejs26.x"],
                }
            },
            rules,
            report,
        )
        assert not report.ok
        assert "not a GA runtime" in report.failures[0]

    def test_a_free_text_runtime_fails(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        conformance._check_runtime_parameter(
            "t.yaml", {"LambdaRuntime": {"Default": "python3.15"}}, rules, report
        )
        assert not report.ok
        assert "no AllowedValues" in report.failures[0]

    def test_an_unknown_offered_runtime_fails(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        conformance._check_runtime_parameter(
            "t.yaml",
            {"LambdaRuntime": {"Default": "python3.15", "AllowedValues": ["python3.15", "go1.x"]}},
            rules,
            report,
        )
        assert not report.ok
        assert "go1.x" in report.failures[0]

    def test_never_expire_log_retention_fails(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        conformance._check_log_retention(
            "t.yaml", {"LogRetentionInDays": {"AllowedValues": [0, 30]}}, {}, rules, report
        )
        assert not report.ok
        assert "never expire" in report.failures[0]

    def test_a_log_group_without_retention_fails(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        conformance._check_log_retention(
            "t.yaml",
            {"LogRetentionInDays": {"AllowedValues": [30]}},
            {"Logs": {"Type": "AWS::Logs::LogGroup", "Properties": {"LogGroupName": "x"}}},
            rules,
            report,
        )
        assert not report.ok
        assert "never expires" in report.failures[0]

    def test_an_event_source_mapping_without_partial_failure_reporting_fails(self) -> None:
        report = conformance.Report()
        template = {
            "Resources": {"Mapping": {"Type": "AWS::Lambda::EventSourceMapping", "Properties": {}}}
        }
        conformance._check_partial_batch_failure(
            "t.yaml", template, {"AWS::Lambda::EventSourceMapping"}, report
        )
        assert not report.ok
        assert "ReportBatchItemFailures" in report.failures[0]

    def test_a_queue_with_no_redrive_policy_anywhere_fails(self) -> None:
        report = conformance.Report()
        template = {"Resources": {"Q": {"Type": "AWS::SQS::Queue", "Properties": {}}}}
        conformance._check_dead_letter_queue("t.yaml", template, {"AWS::SQS::Queue"}, report)
        assert not report.ok
        assert "RedrivePolicy" in report.failures[0]

    @pytest.mark.parametrize("key", ["Resource", "Action"])
    def test_a_wildcard_iam_statement_fails(self, key: str) -> None:
        report = conformance.Report()
        conformance._check_iam_wildcards(
            "t.yaml", {"Doc": {"Effect": "Allow", key: "*", "Sid": "x"}}, report
        )
        assert not report.ok

    def test_a_scoped_iam_statement_passes(self) -> None:
        report = conformance.Report()
        conformance._check_iam_wildcards(
            "t.yaml",
            {
                "Doc": {
                    "Effect": "Allow",
                    "Action": ["s3:GetObject"],
                    "Resource": ["arn:aws:s3:::b/*"],
                }
            },
            report,
        )
        assert report.ok

    def test_a_token_environment_variable_fails(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        template = {
            "Resources": {
                "Fn": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {"Environment": {"Variables": {"GRAFANA_CLOUD_TOKEN": "x"}}},
                }
            }
        }
        conformance._check_environment_secrets("t.yaml", template, rules, report)
        assert not report.ok
        assert "readable by anyone" in report.failures[0]

    def test_a_secret_id_environment_variable_passes(self, rules: dict[str, Any]) -> None:
        report = conformance.Report()
        template = {
            "Resources": {
                "Fn": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {
                        "Environment": {
                            "Variables": {"GRAFANA_CLOUD_CREDENTIALS_SECRET_ID": "loki"}
                        }
                    },
                }
            }
        }
        conformance._check_environment_secrets("t.yaml", template, rules, report)
        assert report.ok


class TestTerraformVariableDefault:
    def test_reads_a_string_default(self, tmp_path: Path) -> None:
        (tmp_path / "variables.tf").write_text(
            'variable "runtime" {\n'
            "  description = <<-EOT\n"
            "    Multi-line, containing the word default to be awkward.\n"
            "  EOT\n"
            "  type        = string\n"
            '  default     = "python3.14"\n'
            "}\n"
        )
        assert conformance.terraform_variable_default(tmp_path, "runtime") == "python3.14"

    def test_returns_none_when_the_variable_has_no_default(self, tmp_path: Path) -> None:
        (tmp_path / "variables.tf").write_text('variable "runtime" {\n  type = string\n}\n')
        assert conformance.terraform_variable_default(tmp_path, "runtime") is None

    def test_returns_none_when_the_variable_is_absent(self, tmp_path: Path) -> None:
        (tmp_path / "variables.tf").write_text('variable "other" {\n  default = "x"\n}\n')
        assert conformance.terraform_variable_default(tmp_path, "runtime") is None


class TestScaffolder:
    @pytest.fixture(autouse=True)
    def isolated_examples_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """Scaffold into a temp directory, never into the real examples/."""
        staged = tmp_path / "examples"
        staged.mkdir()
        for name in (new_example.TEMPLATE_EXAMPLE,):
            (staged / name).mkdir()
            for sub in ("terraform", "cloudformation"):
                (staged / name / sub).mkdir()
            for tf in sorted((REPO_ROOT / "examples" / name / "terraform").glob("*.tf")):
                (staged / name / "terraform" / tf.name).write_text(tf.read_text())
            source = REPO_ROOT / "examples" / name / "cloudformation" / "parameters.example.json"
            (staged / name / "cloudformation" / "parameters.example.json").write_text(
                source.read_text()
            )
        monkeypatch.setattr(new_example, "EXAMPLES_DIR", staged)
        return staged

    def test_rejects_an_invalid_name(self) -> None:
        assert new_example.main(["Not_Valid"]) == 1

    def test_refuses_to_overwrite(self, isolated_examples_dir: Path) -> None:
        (isolated_examples_dir / "taken").mkdir()
        assert new_example.main(["taken"]) == 1

    def test_produces_a_schema_valid_manifest(self, isolated_examples_dir: Path) -> None:
        assert new_example.main(["my-thing"]) == 0
        manifest = yaml.safe_load((isolated_examples_dir / "my-thing" / "example.yaml").read_text())
        assert manifest["name"] == "my-thing"
        assert manifest["status"] == "planned"
        assert manifest["release"]["component"] == "my-thing"
        # Must be a GA runtime: a scaffolded example should not start life on a
        # preview runtime or one that is nearly deprecated.
        rules = conformance.load_yaml(conformance.CONFORMANCE_PATH)
        assert manifest["runtime"]["identifier"] in rules["runtimes"]["ga"]

    def test_converts_the_name_to_a_python_module(self, isolated_examples_dir: Path) -> None:
        assert new_example.main(["my-thing"]) == 0
        handler = isolated_examples_dir / "my-thing" / "src" / "my_thing" / "handler.py"
        assert handler.is_file()
        assert "my_thing.handler.lambda_handler" in handler.read_text()

    def test_the_generated_handler_is_syntactically_valid(
        self, isolated_examples_dir: Path
    ) -> None:
        assert new_example.main(["my-thing"]) == 0
        handler = isolated_examples_dir / "my-thing" / "src" / "my_thing" / "handler.py"
        compile(handler.read_text(), str(handler), "exec")

    def test_rejects_a_runtime_it_cannot_scaffold_yet(self, isolated_examples_dir: Path) -> None:
        """Better a clear refusal than a half-written Node example."""
        assert new_example.main(["my-thing", "--runtime", "nodejs"]) == 1
        assert not (isolated_examples_dir / "my-thing").exists()


class TestReadmeContract:
    """The example README checks.

    These exist because the failures they catch are invisible in the repository
    and only appear for the customer: a link that works here and not in the zip,
    and a `terraform output` that does not exist.
    """

    HEADINGS = "\n".join(conformance.REQUIRED_README_HEADINGS)

    def _example(self, tmp_path: Path, readme: str, outputs: str = "") -> Path:
        example = tmp_path / "an-example"
        (example / "terraform").mkdir(parents=True)
        (example / "terraform" / "main.tf").write_text("", encoding="utf-8")
        (example / "README.md").write_text(readme, encoding="utf-8")
        if outputs:
            (example / "terraform" / "outputs.tf").write_text(outputs, encoding="utf-8")
        return example

    @staticmethod
    def _packaged_example(tmp_path: Path, readme: str) -> tuple[Path, dict[str, Any]]:
        example = tmp_path / "an-example"
        for sub, name, content in (
            ("terraform", "main.tf", ""),
            ("terraform", "terraform.tfvars", "secret = 1\n"),
            ("terraform", ".terraform.lock.hcl", ""),
            ("cloudformation", "template.yaml", "Resources: {}\n"),
            ("cloudformation", "parameters.example.json", "[]\n"),
            ("cloudformation", "extra.yaml", "Resources: {}\n"),
            ("dashboards", "overview.json", "{}\n"),
            ("dashboards", "notes.md", "notes\n"),
            ("src/app", "handler.py", "def lambda_handler(e, c): pass\n"),
            ("dev", "loadgen.py", "print('load')\n"),
            ("tests", "test_handler.py", "def test_ok(): pass\n"),
            ("fixtures", "sample.log", "line\n"),
            ("screenshots", "view.png", "png\n"),
        ):
            target = example / sub / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        for root_file in ("example.yaml", "pyproject.toml", "CHANGELOG.md"):
            (example / root_file).write_text("", encoding="utf-8")
        (example / "README.md").write_text(readme, encoding="utf-8")
        manifest: dict[str, Any] = {
            "name": "an-example",
            "status": "alpha",
            "deliverable": "lambda-zip",
            "iac": {
                "terraform": "terraform",
                "cloudformation": "cloudformation/template.yaml",
            },
        }
        return example, manifest

    def test_the_full_heading_set_passes(self, tmp_path: Path) -> None:
        report = conformance.Report()
        example = self._example(tmp_path, f"# Title\n\n{self.HEADINGS}\n")
        conformance.check_readme(example, {"status": "alpha"}, report)
        assert report.ok, report.failures

    def test_a_missing_heading_fails(self, tmp_path: Path) -> None:
        without = self.HEADINGS.replace("## Troubleshooting\n", "")
        report = conformance.Report()
        conformance.check_readme(
            self._example(tmp_path, f"# Title\n\n{without}\n"), {"status": "alpha"}, report
        )
        assert not report.ok
        assert "## Troubleshooting" in report.failures[0]

    def test_headings_out_of_order_fail(self, tmp_path: Path) -> None:
        """A customer who has read one example navigates the next by shape."""
        reordered = list(conformance.REQUIRED_README_HEADINGS)
        reordered[0], reordered[-1] = reordered[-1], reordered[0]
        report = conformance.Report()
        conformance.check_readme(
            self._example(tmp_path, "# Title\n\n" + "\n".join(reordered) + "\n"),
            {"status": "alpha"},
            report,
        )
        assert not report.ok
        assert "out of order" in " ".join(report.failures)

    def test_a_planned_example_is_exempt_from_the_headings(self, tmp_path: Path) -> None:
        report = conformance.Report()
        conformance.check_readme(
            self._example(tmp_path, "# Title\n\nNot written yet.\n"),
            {"status": "planned"},
            report,
        )
        assert report.ok, report.failures

    @pytest.mark.parametrize(
        "link",
        [
            "](../../docs/loki-ingestion.md)",
            "](../generic-s3)",
            "](  ../../LICENSE)",
            "](<../../docs/x.md>)",
        ],
    )
    def test_a_link_escaping_the_example_fails(self, tmp_path: Path, link: str) -> None:
        """The bundle holds one README and no docs/, so these are dead on delivery."""
        report = conformance.Report()
        conformance.check_readme(
            self._example(tmp_path, f"# Title\n\n{self.HEADINGS}\n\n[x{link}\n"),
            {"status": "alpha"},
            report,
        )
        assert not report.ok
        assert "climbs out of the example directory" in " ".join(report.failures)

    @pytest.mark.parametrize(
        ("target", "escapes"),
        [
            ("../../docs/x.md", True),
            # Still escapes after normalisation, even without a leading `../`.
            ("./../../docs/x.md", True),
            ("../generic-s3", True),
            ("../x.md#frag", True),
            ("./terraform/main.tf", False),
            ("terraform/main.tf", False),
            ("dashboards/x.json#L3", False),
            ("#anchor", False),
            ("https://example.com/a", False),
            ("mailto:a@b.c", False),
            ("/abs/path", False),
            ("", False),
        ],
    )
    def test_link_target_normalisation(self, tmp_path: Path, target: str, escapes: bool) -> None:
        example, manifest = self._packaged_example(
            tmp_path, f"# Title\n\n{self.HEADINGS}\n\n[x]({target})\n"
        )
        (example / "dashboards" / "x.json").write_text("{}", encoding="utf-8")
        report = conformance.Report()
        conformance.check_readme(example, manifest, report)
        assert report.ok is not escapes, report.failures
        if escapes:
            assert "climbs out of the example directory" in report.failures[0]

    @pytest.mark.parametrize("link", ["](./terraform/main.tf)", "](https://example.com/x)"])
    def test_links_that_survive_the_zip_pass(self, tmp_path: Path, link: str) -> None:
        report = conformance.Report()
        conformance.check_readme(
            self._example(tmp_path, f"# Title\n\n{self.HEADINGS}\n\n[x{link}\n"),
            {"status": "alpha"},
            report,
        )
        assert report.ok, report.failures

    @pytest.mark.parametrize(
        ("link", "expected_path"),
        [
            ("](src/app/handler.py)", "src/app/handler.py"),
            ("](./dev/loadgen.py)", "dev/loadgen.py"),
            ("](tests/test_handler.py)", "tests/test_handler.py"),
            ("](fixtures/sample.log)", "fixtures/sample.log"),
            ("](screenshots/view.png)", "screenshots/view.png"),
            ("](terraform/terraform.tfvars)", "terraform/terraform.tfvars"),
            ("](terraform/.terraform.lock.hcl)", "terraform/.terraform.lock.hcl"),
            ("](dashboards/notes.md)", "dashboards/notes.md"),
            ("](cloudformation/extra.yaml)", "cloudformation/extra.yaml"),
            ("](example.yaml)", "example.yaml"),
            ("](terraform/does-not-exist.tf)", "terraform/does-not-exist.tf"),
        ],
    )
    def test_relative_link_to_unshipped_file_fails(
        self, tmp_path: Path, link: str, expected_path: str
    ) -> None:
        """Relative links to repo-only or excluded files are dead in the release zip."""
        report = conformance.Report()
        example, manifest = self._packaged_example(
            tmp_path, f"# Title\n\n{self.HEADINGS}\n\n[x{link}\n"
        )
        conformance.check_readme(example, manifest, report)
        assert not report.ok
        assert any(expected_path in failure for failure in report.failures)

    @pytest.mark.parametrize(
        "link",
        [
            "](./terraform/)",
            "](terraform/main.tf)",
            "](terraform/lambda.zip)",
            "](lambda.zip)",
            "](LICENSE)",
            "](MANIFEST.json)",
            "](cloudformation/template.yaml)",
            "](cloudformation/parameters.example.json)",
            "](dashboards/)",
            "](dashboards/overview.json#L1)",
            "](#what-you-need-before-you-start)",
            "](https://example.com/docs)",
        ],
    )
    def test_relative_links_to_packaged_files_pass(self, tmp_path: Path, link: str) -> None:
        report = conformance.Report()
        example, manifest = self._packaged_example(
            tmp_path, f"# Title\n\n{self.HEADINGS}\n\n[x{link}\n"
        )
        conformance.check_readme(example, manifest, report)
        assert report.ok, report.failures

    @pytest.mark.parametrize(
        ("readme_body", "expected_path"),
        [
            ("[source][ref]\n\n[ref]: src/app/handler.py\n", "src/app/handler.py"),
            ('[loadgen][ref]\n\n[ref]: <./dev/loadgen.py> "Load generator"\n', "dev/loadgen.py"),
            (
                "[missing][ref]\n\n[ref]:\n  terraform/does-not-exist.tf\n",
                "terraform/does-not-exist.tf",
            ),
            (
                "[docs][escape]\n\n[escape]: ../../docs/loki-ingestion.md 'Docs'\n",
                "../../docs/loki-ingestion.md",
            ),
        ],
    )
    def test_reference_style_link_to_unshipped_file_fails(
        self, tmp_path: Path, readme_body: str, expected_path: str
    ) -> None:
        """Reference-style links to unshipped or escaping files are dead in the release zip."""
        report = conformance.Report()
        example, manifest = self._packaged_example(
            tmp_path, f"# Title\n\n{self.HEADINGS}\n\n{readme_body}"
        )
        conformance.check_readme(example, manifest, report)
        assert not report.ok
        assert any(expected_path in failure for failure in report.failures)

    def test_reference_style_links_footnotes_and_code_examples_pass(self, tmp_path: Path) -> None:
        readme = (
            f"# Title\n\n{self.HEADINGS}\n\n"
            "See [tf], [cfn][cfn-ref], [docs][], [anchor][anchor-ref], and note[^1].\n\n"
            "Inline example: `[not-shipped](src/app/handler.py)` "
            "and `[not-shipped]: dev/loadgen.py`.\n\n"
            "```markdown\n"
            "[fenced](src/app/handler.py)\n"
            "[fenced-ref]: tests/test_handler.py\n"
            "```\n\n"
            "~~~\n"
            "[tilde-fenced](fixtures/sample.log)\n"
            "[tilde-ref]: screenshots/view.png\n"
            "~~~\n\n"
            '[tf]: ./terraform/main.tf "Terraform"\n'
            "[cfn-ref]: <cloudformation/template.yaml> 'Template'\n"
            "[docs]: https://example.com/docs (External docs)\n"
            "[anchor-ref]: #what-you-need-before-you-start\n"
            "[^1]: Explanation referencing unshipped files in plain prose.\n"
        )
        report = conformance.Report()
        example, manifest = self._packaged_example(tmp_path, readme)
        conformance.check_readme(example, manifest, report)
        assert report.ok, report.failures

    def test_a_planned_example_is_not_exempt_from_the_link_rule(self, tmp_path: Path) -> None:
        """A broken link is broken whether or not the code exists yet."""
        report = conformance.Report()
        conformance.check_readme(
            self._example(tmp_path, "# Title\n\n[x](../../docs/x.md)\n"),
            {"status": "planned"},
            report,
        )
        assert not report.ok

    def test_an_undeclared_terraform_output_fails(self, tmp_path: Path) -> None:
        report = conformance.Report()
        example = self._example(
            tmp_path,
            f"# Title\n\n{self.HEADINGS}\n\n`terraform output -raw dlq_arn`\n",
            outputs='output "dlq_url" {\n  value = 1\n}\n',
        )
        conformance.check_readme(example, {"status": "alpha"}, report)
        assert not report.ok
        assert "dlq_arn" in report.failures[0]

    def test_a_declared_terraform_output_passes(self, tmp_path: Path) -> None:
        report = conformance.Report()
        example = self._example(
            tmp_path,
            f"# Title\n\n{self.HEADINGS}\n\n`terraform output -raw dlq_arn`\n",
            outputs='output "dlq_arn" {\n  value = 1\n}\n',
        )
        conformance.check_readme(example, {"status": "alpha"}, report)
        assert report.ok, report.failures


class TestEventBridgePrerequisiteGuides:
    @pytest.mark.parametrize(
        ("has_prerequisite", "readme", "site_guide", "missing"),
        [
            (True, "", "", ["examples/an-example/README.md", "docs/examples/an-example.md"]),
            (True, "before", "after", ["docs/examples/an-example.md"]),
            (True, "before", "before", []),
            (False, "", "", []),
        ],
    )
    def test_eventbridge_prerequisite_is_named_before_verification(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        has_prerequisite: bool,
        readme: str,
        site_guide: str,
        missing: list[str],
    ) -> None:
        examples = tmp_path / "examples"
        monkeypatch.setattr(conformance, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(conformance, "EXAMPLES_DIR", examples)
        template = examples / "an-example" / "cloudformation" / "template.yaml"
        template.parent.mkdir(parents=True)
        template.write_text(
            'Outputs:\n  EventBridgePrerequisite:\n    Value: "Enable EventBridge"\n'
            if has_prerequisite
            else "Outputs: {}\n",
            encoding="utf-8",
        )
        for guide, mention in (
            (examples / "an-example" / "README.md", readme),
            (tmp_path / "docs" / "examples" / "an-example.md", site_guide),
        ):
            guide.parent.mkdir(parents=True, exist_ok=True)
            instruction = "Follow the `EventBridgePrerequisite` output.\n\n"
            guide.write_text(
                "## Deploy it\n\n"
                + (instruction if mention == "before" else "")
                + "## Check it worked\n\n"
                + (instruction if mention == "after" else ""),
                encoding="utf-8",
            )

        report = conformance.Report()
        rules = conformance.load_yaml(conformance.CONFORMANCE_PATH)
        conformance.check_template(template, rules, report)
        reported = [
            failure.split(":", 1)[0]
            for failure in report.failures
            if "EventBridgePrerequisite" in failure
        ]
        assert reported == missing, "EventBridgePrerequisite guide violations did not match"


class TestS3CloudFormationGuardrails:
    @staticmethod
    def _template(example: str) -> dict[str, Any]:
        path = REPO_ROOT / "examples" / example / "cloudformation" / "template.yaml"
        return conformance.load_yaml(path, cfn=True)

    @pytest.mark.parametrize(
        "path",
        [
            "common/cloudformation/templates/lambda-s3-loki.reference.yaml",
            "examples/generic-s3/cloudformation/template.yaml",
            "examples/adobe-aem/cloudformation/template.yaml",
        ],
    )
    @pytest.mark.parametrize("populated", [False, True])
    @pytest.mark.parametrize(
        ("output", "prefix", "suffix"),
        [
            ("EventBridgePrerequisite", "", ""),
            ("ManualSubscriptionCommand", "", ""),
            ("ManualSubscriptionCommand", "logs/", ""),
            ("ManualSubscriptionCommand", "logs/", ".gz"),
        ],
    )
    def test_notification_output(
        self, path: str, populated: bool, output: str, prefix: str, suffix: str
    ) -> None:
        template = conformance.load_yaml(REPO_ROOT / path, cfn=True)
        command = template["Outputs"][output]["Value"]["Fn::Sub"]
        # Run only jq, including its actual flags, never the surrounding AWS commands.
        match = re.search(r"\| jq ([^']*)'([^']+)'", command)
        assert match
        flags, program = match.groups()
        program = program.replace("${NotificationQueue.Arn}", "new-queue")
        program = program.replace("${SourcePrefix}", prefix).replace("${SourceSuffix}", suffix)
        expected: dict[str, Any] = {}
        stdin = ""
        if populated:
            expected = {
                "QueueConfigurations": [{"QueueArn": "old-queue"}],
                "TopicConfigurations": [{"TopicArn": "old-topic"}],
                "LambdaFunctionConfigurations": [{"LambdaFunctionArn": "old-function"}],
            }
            stdin = json.dumps({**expected, "ResponseMetadata": {}})
        if output == "EventBridgePrerequisite":
            expected["EventBridgeConfiguration"] = {}
        else:
            entry: dict[str, Any] = {"QueueArn": "new-queue", "Events": ["s3:ObjectCreated:*"]}
            rules = []
            if prefix:
                rules.append({"Name": "prefix", "Value": prefix})
            if suffix:
                rules.append({"Name": "suffix", "Value": suffix})
            if rules:
                entry["Filter"] = {"Key": {"FilterRules": rules}}
            expected.setdefault("QueueConfigurations", []).append(entry)
        result = subprocess.run(
            ["jq", *flags.split(), program],
            input=stdin,
            text=True,
            capture_output=True,
            check=True,
            timeout=5,
        )
        assert json.loads(result.stdout) == expected

    def test_aem_default_visibility_is_six_times_function_timeout(self) -> None:
        template = self._template("adobe-aem")
        resources = template["Resources"]
        timeout = resources["Function"]["Properties"]["Timeout"]["Ref"]
        visibility = resources["NotificationQueue"]["Properties"]["VisibilityTimeout"]["Ref"]
        parameters = template["Parameters"]
        assert parameters[visibility]["Default"] == 6 * parameters[timeout]["Default"], (
            "AEM queue visibility must default to six times the function timeout"
        )

    @pytest.mark.parametrize("example", ["adobe-aem", "generic-s3"])
    @pytest.mark.parametrize(
        ("metric", "expected"),
        [
            (
                "Throttles",
                {
                    "Namespace": "AWS/Lambda",
                    "Statistic": "Sum",
                    "EvaluationPeriods": 1,
                    "Threshold": 1,
                    "ComparisonOperator": "GreaterThanOrEqualToThreshold",
                    "Dimensions": [{"Name": "FunctionName", "Value": {"Ref": "Function"}}],
                },
            ),
            (
                "ApproximateAgeOfOldestMessage",
                {
                    "Namespace": "AWS/SQS",
                    "Statistic": "Maximum",
                    "EvaluationPeriods": 2,
                    "Threshold": 3600,
                    "ComparisonOperator": "GreaterThanThreshold",
                    "Dimensions": [
                        {
                            "Name": "QueueName",
                            "Value": {"Fn::GetAtt": ["NotificationQueue", "QueueName"]},
                        }
                    ],
                },
            ),
        ],
    )
    def test_alarms_match_terraform_and_keep_sns_opt_in(
        self, example: str, metric: str, expected: dict[str, Any]
    ) -> None:
        template = self._template(example)
        alarms = [
            resource
            for resource in template["Resources"].values()
            if resource["Type"] == "AWS::CloudWatch::Alarm"
            and resource["Properties"]["MetricName"] == metric
        ]
        assert len(alarms) == 1, f"{example} must define one {metric} alarm"
        [alarm] = alarms
        assert "Condition" not in alarm, "The alarm must exist even without an SNS topic"
        assert template["Parameters"]["AlarmTopicArn"]["Default"] == ""
        assert template["Conditions"]["HasAlarmTopic"] == {
            "Fn::Not": [{"Fn::Equals": [{"Ref": "AlarmTopicArn"}, ""]}]
        }
        notification = {
            "Fn::If": ["HasAlarmTopic", [{"Ref": "AlarmTopicArn"}], {"Ref": "AWS::NoValue"}]
        }
        expected_properties = {
            **expected,
            "Period": 300,
            "TreatMissingData": "notBreaching",
            "AlarmActions": notification,
            "OKActions": notification,
        }
        properties = alarm["Properties"]
        assert {key: properties.get(key) for key in expected_properties} == expected_properties
        periods = properties["EvaluationPeriods"]
        assert properties.get("DatapointsToAlarm", periods) == periods


class TestQuickStartContract:
    @pytest.mark.parametrize("example", ["generic-s3", "adobe-aem"])
    def test_starter_inputs_match_verification(self, example: str) -> None:
        directory = REPO_ROOT / "examples" / example
        verification = (
            (directory / "README.md")
            .read_text(encoding="utf-8")
            .split("## Check it worked", 1)[1]
            .split("\n## ", 1)[0]
        )
        tfvars = (directory / "terraform" / "terraform.tfvars.example").read_text(encoding="utf-8")
        tf = dict(re.findall(r'^([a-z_]+)\s*=\s*"([^"]*)"', tfvars, re.MULTILINE))
        cfn = {
            row["ParameterKey"]: row["ParameterValue"]
            for row in json.loads(
                (directory / "cloudformation" / "parameters.example.json").read_text(
                    encoding="utf-8"
                )
            )
        }

        services = set(re.findall(r'service_name="([^"]+)"', verification))
        assert {tf["service_name"], cfn["ServiceName"]} == services, (
            "starter service names do not match the verification queries"
        )
        probe = re.search(r"^aws s3 cp \S+ s3://[^/]+/(\S+)", verification, re.MULTILINE)
        assert probe is not None, "verification does not show which S3 key to use"
        key = probe.group(1)
        assert key.startswith(tf["source_prefix"]) and key.endswith(tf["source_suffix"])
        assert key.startswith(cfn["SourcePrefix"]) and key.endswith(cfn.get("SourceSuffix", ""))

    @pytest.mark.parametrize("example", ["generic-s3", "adobe-aem", "docdb-connection-attribution"])
    def test_site_table_covers_the_bundle_configuration(self, example: str) -> None:
        readme = REPO_ROOT / "examples" / example / "README.md"
        site_page = REPO_ROOT / "docs" / "examples" / f"{example}.md"
        variables = re.compile(r"^\| `([A-Z][A-Z0-9_]+)` \|", re.MULTILINE)
        bundle = set(variables.findall(readme.read_text(encoding="utf-8")))
        site = set(variables.findall(site_page.read_text(encoding="utf-8")))
        assert bundle <= site, f"site configuration is missing {sorted(bundle - site)}"


class TestDashboardQuickStarts:
    def test_aem_api_import_posts_both_bundled_dashboards(self, tmp_path: Path) -> None:
        example = REPO_ROOT / "examples" / "adobe-aem"
        readme = (example / "README.md").read_text(encoding="utf-8")
        import_section = readme.split("### Import the dashboards", 1)[1].split("\n## ", 1)[0]
        shell = import_section.split("```bash\n", 1)[1].split("```", 1)[0]
        # Exercise the published shell command with the network boundary replaced.
        result = subprocess.run(
            ["bash", "-ec", 'curl() { printf "%s\\n" "$@"; }\n' + shell],
            cwd=tmp_path,
            env={"GRAFANA_SA_TOKEN": "test-token"},
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        posted = {
            line.removeprefix("@") for line in result.stdout.splitlines() if line.startswith("@")
        }
        bundled = {
            path.relative_to(example).as_posix() for path in (example / "dashboards").glob("*.json")
        }
        assert posted == bundled, "the API import command must send both bundled dashboards"

    def test_docdb_unattributed_stat_uses_an_instant_query(self) -> None:
        dashboard = (
            REPO_ROOT
            / "examples"
            / "docdb-connection-attribution"
            / "dashboards"
            / "connections-by-user.json"
        )
        panels = json.loads(dashboard.read_text(encoding="utf-8"))["panels"]
        targets = next(panel for panel in panels if panel["title"] == "Unattributed")["targets"]
        assert all(target.get("instant") is True for target in targets), (
            "the Unattributed stat must query a single point in time"
        )


class TestRootReadmeTable:
    def test_the_real_table_agrees_with_every_manifest(self) -> None:
        """It said adobe-aem was `planned` long after it was not."""
        report = conformance.Report()
        conformance.check_root_readme(report)
        assert report.ok, report.failures

    def test_the_row_regex_reads_name_runtime_and_status(self) -> None:
        row = "| [`generic-s3`](examples/generic-s3) | Ships things | `python3.14` | alpha |"
        match = conformance._ROOT_TABLE_ROW.search(row)
        assert match is not None
        assert match.group("name") == "generic-s3"
        assert match.group("runtime") == "python3.14"
        assert match.group("status") == "alpha"

    def test_a_row_whose_link_does_not_match_its_name_is_not_read(self) -> None:
        """Guards against a copy-paste that points one example's row at another."""
        row = "| [`generic-s3`](examples/adobe-aem) | x | `python3.14` | alpha |"
        assert conformance._ROOT_TABLE_ROW.search(row) is None


class TestRepoState:
    def test_conformance_passes_on_the_real_repo(self) -> None:
        """The check that keeps every other check honest."""
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "check_conformance.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr


class TestReleaseLockfiles:
    """release-please bumps a package's manifest but not the workspace lock files.

    Without an extra-files entry per package, every release leaves uv.lock or
    package-lock.json recording the old version, and the next `uv` or `npm` run
    rewrites it, leaving a dirty tree after every release.
    """

    def _repo(self, tmp_path: Path) -> Path:
        (tmp_path / "examples" / "an-example").mkdir(parents=True)
        (tmp_path / "examples" / "an-example" / "pyproject.toml").write_text(
            '[project]\nname = "grafana-cloud-example-an-example"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        (tmp_path / "common" / "nodejs").mkdir(parents=True)
        (tmp_path / "package-lock.json").write_text(
            '{"packages": {"common/nodejs": {"version": "0.1.0"}}}', encoding="utf-8"
        )
        return tmp_path

    @staticmethod
    def _config(python_extra: list[Any], node_extra: list[Any]) -> dict[str, Any]:
        return {
            "packages": {
                "examples/an-example": {"release-type": "python", "extra-files": python_extra},
                "common/nodejs": {"release-type": "node", "extra-files": node_extra},
            }
        }

    UV_ENTRY: ClassVar[dict[str, str]] = {
        "type": "toml",
        "path": "/uv.lock",
        "jsonpath": "$.package[?(@.name.value=='grafana-cloud-example-an-example')].version",
    }
    NPM_ENTRY: ClassVar[dict[str, str]] = {
        "type": "json",
        "path": "/package-lock.json",
        "jsonpath": "$.packages['common/nodejs'].version",
    }

    def test_both_lock_entries_pass(self, tmp_path: Path) -> None:
        report = conformance.Report()
        conformance.check_release_lockfiles(
            self._config(["pyproject.toml", self.UV_ENTRY], [self.NPM_ENTRY]),
            self._repo(tmp_path),
            report,
        )
        assert report.ok, report.failures

    def test_a_python_package_without_the_uv_lock_entry_fails(self, tmp_path: Path) -> None:
        report = conformance.Report()
        conformance.check_release_lockfiles(
            self._config(["pyproject.toml"], [self.NPM_ENTRY]), self._repo(tmp_path), report
        )
        assert not report.ok
        assert "uv.lock" in report.failures[0]

    def test_a_uv_lock_entry_for_another_project_fails(self, tmp_path: Path) -> None:
        """A copied entry that still names the example it was copied from."""
        wrong = {
            **self.UV_ENTRY,
            "jsonpath": self.UV_ENTRY["jsonpath"].replace("an-example", "other"),
        }
        report = conformance.Report()
        conformance.check_release_lockfiles(
            self._config([wrong], [self.NPM_ENTRY]), self._repo(tmp_path), report
        )
        assert not report.ok

    def test_a_node_workspace_package_without_the_lock_entry_fails(self, tmp_path: Path) -> None:
        report = conformance.Report()
        conformance.check_release_lockfiles(
            self._config([self.UV_ENTRY], []), self._repo(tmp_path), report
        )
        assert not report.ok
        assert "package-lock.json" in report.failures[0]


def _tf_variable_body(tf_path: Path, name: str) -> str:
    text = tf_path.read_text(encoding="utf-8")
    for match in conformance._TF_VARIABLE_BLOCK.finditer(text):
        if match.group("name") == name:
            return match.group("body")
    raise AssertionError(f'variable "{name}" not found in {tf_path}')


class TestDocDbTerraformAndCloudFormationGuards:
    def test_timeout_minimum_exceeds_handler_twelve_second_reserve(self) -> None:
        docdb_dir = REPO_ROOT / "examples" / "docdb-connection-attribution"

        tf_body = _tf_variable_body(docdb_dir / "terraform" / "variables.tf", "timeout_seconds")
        match = re.search(
            r"condition\s*=\s*var\.timeout_seconds\s*>=\s*(\d+)\s*&&\s*var\.timeout_seconds\s*<=\s*(\d+)",
            tf_body,
        )
        assert match is not None, "timeout_seconds validation bounds not found"
        tf_min, tf_max = int(match.group(1)), int(match.group(2))
        assert tf_min >= 13, f"Terraform timeout_seconds minimum {tf_min}s cannot pass 12s reserve"
        assert tf_max == 900

        template = conformance.load_yaml(docdb_dir / "cloudformation" / "template.yaml", cfn=True)
        cfn_param = template["Parameters"]["TimeoutSeconds"]
        assert cfn_param["MinValue"] >= 13, (
            f"CFN TimeoutSeconds MinValue {cfn_param['MinValue']}s cannot pass 12s reserve"
        )
        assert cfn_param["MaxValue"] == 900
        assert cfn_param["MinValue"] <= cfn_param["Default"] <= cfn_param["MaxValue"]

    def test_terraform_architecture_rejects_x86_64_when_bundled_for_arm64(self) -> None:
        docdb_dir = REPO_ROOT / "examples" / "docdb-connection-attribution"
        manifest = conformance.load_yaml(docdb_dir / "example.yaml")
        declared_arch = manifest["runtime"]["architecture"]
        assert declared_arch == "arm64"

        tf_body = _tf_variable_body(docdb_dir / "terraform" / "variables.tf", "architecture")
        match = re.search(
            r"condition\s*=\s*contains\(\[(?P<values>[^\]]+)\],\s*var\.architecture\)",
            tf_body,
        )
        assert match is not None, "architecture validation allowlist not found"
        allowed = json.loads(f"[{match.group('values')}]")
        assert allowed == [declared_arch], (
            f"Terraform architecture allows {allowed!r}, expected only [{declared_arch!r}]"
        )


class TestRuntimeAndArchitectureAgreement:
    @staticmethod
    def _write_example(
        tmp_path: Path,
        *,
        manifest_arch: str,
        tf_arch: str | None = "arm64",
        cfn_arch_param: str | None = None,
        cfn_fn_arches: list[str] | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        example_dir = tmp_path / "an-example"
        (example_dir / "terraform").mkdir(parents=True)
        (example_dir / "cloudformation").mkdir(parents=True)
        tf_vars = 'variable "runtime" {\n  type = string\n  default = "python3.15"\n}\n'
        if tf_arch is not None:
            tf_vars += f'variable "architecture" {{\n  type = string\n  default = "{tf_arch}"\n}}\n'
        (example_dir / "terraform" / "variables.tf").write_text(tf_vars, encoding="utf-8")

        params: dict[str, Any] = {"LambdaRuntime": {"Type": "String", "Default": "python3.15"}}
        if cfn_arch_param is not None:
            params["Architecture"] = {"Type": "String", "Default": cfn_arch_param}
        fn_props: dict[str, Any] = {"Runtime": {"Ref": "LambdaRuntime"}}
        if cfn_fn_arches is not None:
            fn_props["Architectures"] = cfn_fn_arches
        cfn = {
            "Parameters": params,
            "Resources": {"Function": {"Type": "AWS::Lambda::Function", "Properties": fn_props}},
        }
        (example_dir / "cloudformation" / "template.yaml").write_text(
            yaml.safe_dump(cfn), encoding="utf-8"
        )
        manifest = {
            "name": "an-example",
            "status": "alpha",
            "runtime": {"identifier": "python3.15", "architecture": manifest_arch},
            "iac": {"terraform": "terraform", "cloudformation": "cloudformation/template.yaml"},
        }
        return example_dir, manifest

    def test_matching_architecture_passes(self, tmp_path: Path) -> None:
        rules = conformance.load_yaml(conformance.CONFORMANCE_PATH)
        example_dir, manifest = self._write_example(
            tmp_path, manifest_arch="arm64", tf_arch="arm64", cfn_arch_param="arm64"
        )
        report = conformance.Report()
        conformance.check_runtime_agreement(example_dir, manifest, rules, report)
        assert report.ok, report.failures

    def test_mismatched_terraform_architecture_default_fails(self, tmp_path: Path) -> None:
        rules = conformance.load_yaml(conformance.CONFORMANCE_PATH)
        example_dir, manifest = self._write_example(
            tmp_path, manifest_arch="x86_64", tf_arch="arm64", cfn_arch_param="x86_64"
        )
        report = conformance.Report()
        conformance.check_runtime_agreement(example_dir, manifest, rules, report)
        assert not report.ok
        assert any("architecture" in f for f in report.failures)

    @pytest.mark.parametrize(
        ("cfn_arch_param", "cfn_fn_arches"),
        [
            pytest.param("arm64", None, id="cfn-parameter"),
            pytest.param(None, ["arm64"], id="cfn-literal-function"),
        ],
    )
    def test_mismatched_cloudformation_architecture_fails(
        self,
        tmp_path: Path,
        cfn_arch_param: str | None,
        cfn_fn_arches: list[str] | None,
    ) -> None:
        rules = conformance.load_yaml(conformance.CONFORMANCE_PATH)
        example_dir, manifest = self._write_example(
            tmp_path,
            manifest_arch="x86_64",
            tf_arch="x86_64",
            cfn_arch_param=cfn_arch_param,
            cfn_fn_arches=cfn_fn_arches,
        )
        report = conformance.Report()
        conformance.check_runtime_agreement(example_dir, manifest, rules, report)
        assert not report.ok
        assert any("architecture" in f.lower() for f in report.failures)


def test_packaged_terraform_rejects_aws_v5(tmp_path: Path) -> None:
    terraform = shutil.which("terraform")
    assert terraform is not None, "Terraform is required to check provider resolution"
    cli_config = tmp_path / "terraform.rc"
    cli_config.touch()
    env = {"HOME": str(tmp_path), "TF_CLI_CONFIG_FILE": str(cli_config), "CHECKPOINT_DISABLE": "1"}

    lambda_zip = tmp_path / "lambda.zip"
    lambda_zip.touch()
    bundle = tmp_path / "bundle"
    packager.build_terraform(
        packager.load_example("docdb-connection-attribution"), bundle, lambda_zip
    )
    root = bundle / "terraform"

    # The lock command checks versions and hashes, but never runs the provider.
    # A local mirror with only v5 reproduces the resolver choice without a download.
    mirror = tmp_path / "mirror"
    provider_dir = mirror / "registry.terraform.io" / "hashicorp" / "aws"
    provider_dir.mkdir(parents=True)
    with zipfile.ZipFile(
        provider_dir / "terraform-provider-aws_5.100.0_linux_amd64.zip", "w"
    ) as zip_:
        zip_.writestr("terraform-provider-aws_v5.100.0", "not an executable")

    subprocess.run([terraform, "get", "-no-color"], cwd=root, env=env, check=True, timeout=15)
    lock = subprocess.run(
        [
            terraform,
            "providers",
            "lock",
            "-no-color",
            "-platform=linux_amd64",
            f"-fs-mirror={mirror}",
        ],
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert lock.returncode != 0, "packaged Terraform accepted AWS provider v5"
    diagnostic = " ".join(lock.stderr.split())
    assert "no available releases match the given constraints" in diagnostic, lock.stderr


class TestPackagedBundlePaths:
    @staticmethod
    def _scaffold_bundle_example(
        tmp_path: Path, readme: str = "# Example\n"
    ) -> tuple[Path, Path, dict[str, Any]]:
        modules_dir = tmp_path / "common-modules"
        (modules_dir / "demo-mod").mkdir(parents=True)
        (modules_dir / "demo-mod" / "main.tf").write_text("", encoding="utf-8")
        (modules_dir / "demo-mod" / ".terraform.lock.hcl").write_text("", encoding="utf-8")

        example_dir = tmp_path / "an-example"
        for sub, name, content in (
            ("src/an_example", "handler.py", "def lambda_handler(e, c): return {}\n"),
            ("dev", "loadgen.py", "print('x')\n"),
            (
                "terraform",
                "main.tf",
                'module "demo" {\n  source = "../../../common/terraform/modules/demo-mod"\n}\n',
            ),
            ("terraform", "terraform.tfvars", "secret = 1\n"),
            ("terraform", ".terraform.lock.hcl", ""),
            ("cloudformation", "template.yaml", "Resources: {}\n"),
            ("cloudformation", "parameters.example.json", "[]\n"),
            ("cloudformation", "extra.yaml", "Resources: {}\n"),
            ("dashboards", "overview.json", "{}\n"),
            ("dashboards", "notes.md", "notes\n"),
        ):
            target = example_dir / sub / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        (example_dir / "README.md").write_text(readme, encoding="utf-8")
        (example_dir / "pyproject.toml").write_text(
            '[project]\nname = "an-example"\nversion = "0.1.0"\n', encoding="utf-8"
        )
        manifest: dict[str, Any] = {
            "name": "an-example",
            "status": "alpha",
            "deliverable": "lambda-zip",
            "runtime": {"identifier": "python3.15", "architecture": "arm64"},
            "lambda": {"handler": "an_example.handler.lambda_handler", "package_root": "src"},
            "iac": {"terraform": "terraform", "cloudformation": "cloudformation/template.yaml"},
        }
        (tmp_path / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
        return example_dir, modules_dir, manifest

    def test_packaged_bundle_paths_matches_built_archive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The conformance path index must match what `package_example.package` ships."""
        example_dir, modules_dir, manifest = self._scaffold_bundle_example(tmp_path)
        monkeypatch.setattr(packager, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(packager, "_install_third_party", lambda _ex, _dir: None)
        monkeypatch.setattr(packager, "COMMON_TF_MODULES", modules_dir)

        archive = packager.package(packager.Example(example_dir, manifest), tmp_path / "dist")
        prefix = "an-example-0.1.0/"
        with zipfile.ZipFile(archive) as handle:
            actual = {name.removeprefix(prefix).rstrip("/") for name in handle.namelist()}

        expected = packager.packaged_bundle_paths(
            example_dir, manifest, common_tf_modules=modules_dir
        ) - {"."}
        assert actual == expected

    def test_packaged_bundle_paths_follows_symlinked_directories_and_readme_links(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Files copied through symlinked directories must appear in the index and README check."""
        headings = "\n".join(conformance.REQUIRED_README_HEADINGS)
        readme = (
            f"# Example\n\n{headings}\n\n"
            "See [extra](terraform/linked/extra.tf) and [nested](terraform/linked/nested/sub.tf).\n"
            "Also [alias][alias-ref].\n\n"
            "[alias-ref]: terraform/alias/extra.tf\n"
        )
        example_dir, modules_dir, manifest = self._scaffold_bundle_example(tmp_path, readme=readme)

        shared_tf = tmp_path / "shared-tf"
        (shared_tf / "nested").mkdir(parents=True)
        (shared_tf / "extra.tf").write_text("# extra\n", encoding="utf-8")
        (shared_tf / "nested" / "sub.tf").write_text("# nested\n", encoding="utf-8")
        (example_dir / "terraform" / "linked").symlink_to(shared_tf)
        (example_dir / "terraform" / "alias").symlink_to(shared_tf)

        monkeypatch.setattr(packager, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(packager, "_install_third_party", lambda _ex, _dir: None)
        monkeypatch.setattr(packager, "COMMON_TF_MODULES", modules_dir)

        archive = packager.package(packager.Example(example_dir, manifest), tmp_path / "dist")
        prefix = "an-example-0.1.0/"
        with zipfile.ZipFile(archive) as handle:
            actual = {name.removeprefix(prefix).rstrip("/") for name in handle.namelist()}

        expected = packager.packaged_bundle_paths(
            example_dir, manifest, common_tf_modules=modules_dir
        ) - {"."}
        assert "terraform/linked/extra.tf" in expected
        assert "terraform/linked/nested/sub.tf" in expected
        assert "terraform/alias/extra.tf" in expected
        assert actual == expected

        report = conformance.Report()
        conformance.check_readme(example_dir, manifest, report)
        assert report.ok, report.failures

    def test_packaged_bundle_paths_avoids_symlink_cycles(self, tmp_path: Path) -> None:
        """Symlink cycles in a source tree must not cause infinite recursion."""
        example_dir, modules_dir, manifest = self._scaffold_bundle_example(tmp_path)
        tf_dir = example_dir / "terraform"
        (tf_dir / "self-loop").symlink_to(tf_dir)
        (tf_dir / "sub").mkdir()
        (tf_dir / "sub" / "parent-loop").symlink_to(tf_dir)

        paths = packager.packaged_bundle_paths(example_dir, manifest, common_tf_modules=modules_dir)
        assert "terraform/main.tf" in paths


class TestCommonLibraryReleaseCoupling:
    """Every non-planned example vendoring a common library must be wired for fan-out."""

    @staticmethod
    def _python_dep_floor(dependencies: list[str], package_name: str) -> tuple[int, ...] | None:
        for dep in dependencies:
            match = re.match(
                r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(.*)$",
                dep,
            )
            if match is None:
                continue
            normalized = re.sub(r"[-_.]+", "-", match.group(1)).lower()
            if normalized != package_name:
                continue
            spec = match.group(2).strip()
            floor = re.match(r"^>=\s*(\d+\.\d+\.\d+)$", spec)
            return tuple(int(part) for part in floor.group(1).split(".")) if floor else None
        return None

    def test_every_consuming_example_pins_a_common_library_floor(self) -> None:
        config = json.loads((REPO_ROOT / "release-please-config.json").read_text(encoding="utf-8"))
        manifest_versions = json.loads(
            (REPO_ROOT / ".release-please-manifest.json").read_text(encoding="utf-8")
        )
        packages = config["packages"]

        common_py_ver = tuple(
            int(part)
            for part in tomllib.loads(
                (REPO_ROOT / "common" / "python" / "pyproject.toml").read_text(encoding="utf-8")
            )["project"]["version"].split(".")
        )
        common_js_ver = tuple(
            int(part)
            for part in json.loads(
                (REPO_ROOT / "common" / "nodejs" / "package.json").read_text(encoding="utf-8")
            )["version"].split(".")
        )

        for example_dir in sorted((REPO_ROOT / "examples").iterdir()):
            manifest_path = example_dir / "example.yaml"
            if not manifest_path.is_file():
                continue
            manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("status") == "planned":
                continue

            pkg_key = f"examples/{example_dir.name}"
            assert pkg_key in packages, f"{pkg_key} missing from release-please-config.json"
            assert pkg_key in manifest_versions, (
                f"{pkg_key} missing from .release-please-manifest.json"
            )

            runtime = str((manifest.get("runtime") or {}).get("identifier", ""))
            if runtime.startswith("python"):
                pyproject = tomllib.loads(
                    (example_dir / "pyproject.toml").read_text(encoding="utf-8")
                )
                deps = pyproject["project"].get("dependencies", [])
                floor = self._python_dep_floor(deps, "grafana-cloud-common")
                assert floor is not None, (
                    f"{pkg_key}/pyproject.toml must pin grafana-cloud-common>=X.Y.Z "
                    f"so common-python releases fan out to it"
                )
                assert floor <= common_py_ver

            pkg_json_path = example_dir / "package.json"
            if pkg_json_path.is_file():
                pkg_json = json.loads(pkg_json_path.read_text(encoding="utf-8"))
                deps = pkg_json.get("dependencies", {})
                if "@grafana-cloud/common" in deps:
                    floor_match = re.match(r"^>=\s*(\d+\.\d+\.\d+)$", deps["@grafana-cloud/common"])
                    assert floor_match is not None, (
                        f"{pkg_key}/package.json must pin @grafana-cloud/common to >=X.Y.Z"
                    )
                    js_floor = tuple(int(part) for part in floor_match.group(1).split("."))
                    assert js_floor <= common_js_ver

    @pytest.fixture
    def demo_app(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        (tmp_path / "common" / "python").mkdir(parents=True)
        (tmp_path / "common" / "python" / "pyproject.toml").write_text(
            '[project]\nname = "grafana-cloud-common"\nversion = "0.3.1"\n', encoding="utf-8"
        )
        (tmp_path / "common" / "nodejs").mkdir(parents=True)
        (tmp_path / "common" / "nodejs" / "package.json").write_text(
            '{"name": "@grafana-cloud/common", "version": "0.2.1"}\n', encoding="utf-8"
        )
        (tmp_path / "common" / "cloudformation" / "templates").mkdir(parents=True)
        (tmp_path / "common" / "cloudformation" / "conformance.yaml").write_text(
            (REPO_ROOT / "common" / "cloudformation" / "conformance.yaml").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )
        (tmp_path / "common" / "schemas").mkdir(parents=True)
        (tmp_path / "common" / "schemas" / "example.schema.json").write_text(
            (REPO_ROOT / "common" / "schemas" / "example.schema.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

        example = tmp_path / "examples" / "demo-app"
        for sub in ("src/demo_app", "tests", "terraform", "cloudformation"):
            (example / sub).mkdir(parents=True)
        (example / "src" / "demo_app" / "handler.py").write_text(
            "from grafana_cloud_common import get_logger\n", encoding="utf-8"
        )
        (example / "tests" / "test_demo.py").write_text("def test_ok(): pass\n", encoding="utf-8")
        (example / "pyproject.toml").write_text(
            '[project]\nname = "grafana-cloud-example-demo-app"\nversion = "0.1.0"\n'
            'dependencies = ["grafana-cloud-common>=0.3.1"]\n',
            encoding="utf-8",
        )
        (example / "example.yaml").write_text(
            yaml.safe_dump(
                {
                    "name": "demo-app",
                    "title": "Demo application",
                    "summary": "Demo application shipping logs to Grafana Cloud Loki.",
                    "status": "alpha",
                    "platform": "aws",
                    "deliverable": "lambda-zip",
                    "runtime": {"identifier": "python3.15", "architecture": "arm64"},
                    "lambda": {"handler": "demo_app.handler.lambda_handler", "package_root": "src"},
                    "destinations": ["grafana-cloud-loki"],
                    "iac": {
                        "terraform": "terraform",
                        "cloudformation": "cloudformation/template.yaml",
                    },
                    "release": {"component": "demo-app"},
                }
            ),
            encoding="utf-8",
        )
        readme_body = (
            "# Demo\n\n"
            + "\n".join(conformance.REQUIRED_README_HEADINGS).replace(
                "## Check it worked",
                "See `EventBridgePrerequisite`.\n\n## Check it worked",
            )
            + "\n"
        )
        (example / "README.md").write_text(readme_body, encoding="utf-8")
        (tmp_path / "docs" / "examples").mkdir(parents=True)
        (tmp_path / "docs" / "examples" / "demo-app.md").write_text(readme_body, encoding="utf-8")
        (example / "terraform" / "variables.tf").write_text(
            'variable "runtime" {\n  type = string\n  default = "python3.15"\n}\n'
            'variable "architecture" {\n  type = string\n  default = "arm64"\n}\n',
            encoding="utf-8",
        )
        (example / "cloudformation" / "template.yaml").write_text(
            (REPO_ROOT / "examples" / "generic-s3" / "cloudformation" / "template.yaml").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )

        (tmp_path / "README.md").write_text(
            "| [`demo-app`](examples/demo-app) | Demo | `python3.15` | alpha |\n",
            encoding="utf-8",
        )
        (tmp_path / "uv.lock").write_text("", encoding="utf-8")
        (tmp_path / "package-lock.json").write_text(
            '{"packages": {"common/nodejs": {"version": "0.2.1"}}}\n', encoding="utf-8"
        )
        py_jsonpath = "$.package[?(@.name.value=='grafana-cloud-common')].version"
        ex_jsonpath = "$.package[?(@.name.value=='grafana-cloud-example-demo-app')].version"
        (tmp_path / "release-please-config.json").write_text(
            json.dumps(
                {
                    "packages": {
                        "common/python": {
                            "component": "common-python",
                            "release-type": "python",
                            "extra-files": [
                                "pyproject.toml",
                                {
                                    "type": "toml",
                                    "path": "/uv.lock",
                                    "jsonpath": py_jsonpath,
                                },
                            ],
                        },
                        "common/nodejs": {
                            "component": "common-nodejs",
                            "release-type": "node",
                            "extra-files": [
                                {
                                    "type": "json",
                                    "path": "/package-lock.json",
                                    "jsonpath": "$.packages['common/nodejs'].version",
                                }
                            ],
                        },
                        "examples/demo-app": {
                            "component": "demo-app",
                            "release-type": "python",
                            "extra-files": [
                                "pyproject.toml",
                                {
                                    "type": "toml",
                                    "path": "/uv.lock",
                                    "jsonpath": ex_jsonpath,
                                },
                            ],
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        (tmp_path / ".release-please-manifest.json").write_text(
            '{"common/python": "0.3.1", "common/nodejs": "0.2.1", "examples/demo-app": "0.1.0"}\n',
            encoding="utf-8",
        )

        monkeypatch.setattr(conformance, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(conformance, "EXAMPLES_DIR", tmp_path / "examples")
        monkeypatch.setattr(
            conformance, "RELEASE_CONFIG_PATH", tmp_path / "release-please-config.json"
        )
        monkeypatch.setattr(
            conformance, "SCHEMA_PATH", tmp_path / "common" / "schemas" / "example.schema.json"
        )
        monkeypatch.setattr(
            conformance,
            "CONFORMANCE_PATH",
            tmp_path / "common" / "cloudformation" / "conformance.yaml",
        )
        return example

    def test_conformance_rejects_unpinned_common_dependency(
        self, demo_app: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert conformance.main([]) == 0, capsys.readouterr().err

        (demo_app / "pyproject.toml").write_text(
            '[project]\nname = "grafana-cloud-example-demo-app"\nversion = "0.1.0"\n'
            'dependencies = ["grafana-cloud-common"]\n',
            encoding="utf-8",
        )
        assert conformance.main([]) == 1
        assert "grafana-cloud-common" in capsys.readouterr().err

    def test_conformance_rejects_stale_shared_terraform_module_digest(
        self, demo_app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        module_root = tmp_path / "common" / "terraform" / "modules"
        used_module = module_root / "used"
        used_module.mkdir(parents=True)
        module_file = used_module / "main.tf"
        module_file.write_text('output "value" { value = "before" }\n', encoding="utf-8")
        (demo_app / "terraform" / "main.tf").write_text(
            'module "used" {\n  source = "../../../common/terraform/modules/used"\n}\n',
            encoding="utf-8",
        )

        assert conformance.main([]) == 1, "lint accepted a shared module without a digest"
        marker = demo_app / "terraform-modules.sha256"
        label = "examples/demo-app/terraform-modules.sha256"
        assert label in capsys.readouterr().err
        assert conformance.main(["--update-terraform-digests"]) == 0
        before = marker.read_bytes()
        assert conformance.main([]) == 0, capsys.readouterr().err

        unused_module = module_root / "unused"
        unused_module.mkdir()
        (unused_module / "main.tf").write_text("# not vendored\n", encoding="utf-8")
        (used_module / ".terraform.lock.hcl").write_text("# local lockfile\n", encoding="utf-8")
        assert conformance.main([]) == 0, capsys.readouterr().err

        module_file.write_text('output "value" { value = "after" }\n', encoding="utf-8")
        assert conformance.main([]) == 1
        assert label in capsys.readouterr().err
        assert marker.read_bytes() == before
        assert conformance.main(["--update-terraform-digests"]) == 0
        assert marker.read_bytes() != before
        assert conformance.main([]) == 0, capsys.readouterr().err


class TestFanoutCommonRelease:
    def test_parse_common_tags_selects_highest_shared_library_versions(self) -> None:
        parsed = fanout.parse_common_tags(
            [
                "generic-s3-v0.3.2",
                "common-python-v0.3.1",
                "common-python-v0.3.2",
                "common-nodejs-v0.2.2",
                "adobe-aem-v0.4.2",
            ]
        )
        assert parsed == {"common-python": "0.3.2", "common-nodejs": "0.2.2"}

    def test_apply_common_floor_bumps_python_and_node_and_skips_planned(
        self, tmp_path: Path
    ) -> None:
        py_ex = tmp_path / "examples" / "py-ex"
        py_ex.mkdir(parents=True)
        (py_ex / "example.yaml").write_text("name: py-ex\nstatus: alpha\n", encoding="utf-8")
        (py_ex / "pyproject.toml").write_text(
            '[project]\nname = "py-ex"\nversion = "0.1.0"\n'
            "# keep comment\n"
            'dependencies = [\n  "grafana-cloud-common>=0.3.1",\n  "boto3>=1.40.0",\n]\n',
            encoding="utf-8",
        )

        js_ex = tmp_path / "examples" / "js-ex"
        js_ex.mkdir(parents=True)
        (js_ex / "example.yaml").write_text("name: js-ex\nstatus: alpha\n", encoding="utf-8")
        (js_ex / "package.json").write_text(
            json.dumps(
                {
                    "name": "js-ex",
                    "version": "0.1.0",
                    "dependencies": {"@grafana-cloud/common": ">=0.2.0"},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        planned_ex = tmp_path / "examples" / "planned-ex"
        planned_ex.mkdir(parents=True)
        (planned_ex / "example.yaml").write_text(
            "name: planned-ex\nstatus: planned\n", encoding="utf-8"
        )
        (planned_ex / "pyproject.toml").write_text(
            '[project]\nname = "planned-ex"\nversion = "0.1.0"\n'
            'dependencies = ["grafana-cloud-common"]\n',
            encoding="utf-8",
        )

        config = {
            "packages": {
                "examples/py-ex": {"component": "py-ex"},
                "examples/js-ex": {"component": "js-ex"},
                "examples/planned-ex": {"component": "planned-ex"},
            }
        }
        bumps, changed = fanout.apply_common_floor_bumps(
            tmp_path,
            config,
            {"common-python": "0.3.2", "common-nodejs": "0.2.2"},
        )
        assert [(b.example, b.previous_spec, b.new_spec) for b in bumps] == [
            ("js-ex", ">=0.2.0", ">=0.2.2"),
            ("py-ex", "grafana-cloud-common>=0.3.1", "grafana-cloud-common>=0.3.2"),
        ]
        assert changed == [
            Path("examples/js-ex/package.json"),
            Path("examples/py-ex/pyproject.toml"),
        ]
        py_text = (py_ex / "pyproject.toml").read_text(encoding="utf-8")
        assert "# keep comment" in py_text
        assert '"grafana-cloud-common>=0.3.2"' in py_text
        assert (
            json.loads((js_ex / "package.json").read_text(encoding="utf-8"))["dependencies"][
                "@grafana-cloud/common"
            ]
            == ">=0.2.2"
        )
        assert '"grafana-cloud-common"' in (planned_ex / "pyproject.toml").read_text(
            encoding="utf-8"
        )

        # Idempotent on repeat for the same target versions.
        bumps_again, changed_again = fanout.apply_common_floor_bumps(
            tmp_path,
            config,
            {"common-python": "0.3.2", "common-nodejs": "0.2.2"},
        )
        assert bumps_again == []
        assert changed_again == []

    def test_open_or_update_fanout_pr_creates_branch_pr_and_arms_automerge(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "examples" / "generic-s3" / "pyproject.toml"
        target.parent.mkdir(parents=True)
        target.write_text('dependencies = ["grafana-cloud-common>=0.3.2"]\n', encoding="utf-8")
        bumps = [
            fanout.BumpResult(
                example="generic-s3",
                component="common-python",
                target_version="0.3.2",
                previous_spec="grafana-cloud-common>=0.3.1",
                new_spec="grafana-cloud-common>=0.3.2",
                manifest_path=Path("examples/generic-s3/pyproject.toml"),
            )
        ]

        calls: list[tuple[list[str], str | None]] = []

        def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append((cmd, kwargs.get("input")))
            if cmd[:3] == ["git", "rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="deadbeef\n", stderr="")
            if cmd[:3] == ["git", "rev-parse", "HEAD^{tree}"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="tree0\n", stderr="")
            if cmd[:4] == ["gh", "api", "--method", "POST"]:
                endpoint = cmd[4]
                if endpoint.endswith("/git/blobs"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="blob1\n", stderr="")
                if endpoint.endswith("/git/trees"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="tree1\n", stderr="")
                if endpoint.endswith("/git/commits"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="commit1\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:2] == ["gh", "api"] and "/git/ref/heads/" in cmd[2]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Not Found")
            if cmd[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="[]\n", stderr="")
            if cmd[:3] == ["gh", "pr", "create"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="https://github.com/o/r/pull/412\n", stderr=""
                )
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected command: {cmd}")

        pr_number = fanout.open_or_update_fanout_pr(
            tmp_path,
            "o/r",
            bumps,
            [Path("examples/generic-s3/pyproject.toml")],
            {"common-python": "0.3.2"},
            run_cmd=fake_run,
        )
        assert pr_number == 412
        commit_call = next(
            payload
            for cmd, payload in calls
            if len(cmd) > 4 and cmd[4].endswith("/git/commits") and payload is not None
        )
        commit_json = json.loads(commit_call)
        assert commit_json["message"].startswith("deps: vendor common-python 0.3.2\n")
        pr_list_cmd = next(cmd for cmd, _ in calls if cmd[:3] == ["gh", "pr", "list"])
        json_fields = pr_list_cmd[pr_list_cmd.index("--json") + 1].split(",")
        assert {
            "number",
            "url",
            "isCrossRepository",
            "headRepositoryOwner",
            "headRepository",
            "baseRefName",
            "headRefName",
            "headRefOid",
        }.issubset(json_fields)
        assert any(cmd[:3] == ["gh", "pr", "create"] for cmd, _ in calls)
        merge_cmd = next(cmd for cmd, _ in calls if cmd[:3] == ["gh", "pr", "merge"])
        assert "--auto" in merge_cmd
        assert "--match-head-commit" in merge_cmd
        assert merge_cmd[merge_cmd.index("--match-head-commit") + 1] == "commit1"

    def test_open_or_update_fanout_pr_updates_existing_pr_and_handles_clean_status(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "examples" / "generic-s3" / "pyproject.toml"
        target.parent.mkdir(parents=True)
        target.write_text('dependencies = ["grafana-cloud-common>=0.3.2"]\n', encoding="utf-8")
        bumps = [
            fanout.BumpResult(
                example="generic-s3",
                component="common-python",
                target_version="0.3.2",
                previous_spec="grafana-cloud-common>=0.3.1",
                new_spec="grafana-cloud-common>=0.3.2",
                manifest_path=Path("examples/generic-s3/pyproject.toml"),
            )
        ]

        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[:3] == ["git", "rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="deadbeef\n", stderr="")
            if cmd[:3] == ["git", "rev-parse", "HEAD^{tree}"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="tree0\n", stderr="")
            if cmd[:4] == ["gh", "api", "--method", "POST"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="sha1\n", stderr="")
            if cmd[:4] == ["gh", "api", "--method", "PATCH"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:2] == ["gh", "api"] and "/git/ref/heads/" in cmd[2]:
                return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
            if cmd[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        [
                            {
                                "number": 99,
                                "url": "https://github.com/o/r/pull/99",
                                "isCrossRepository": False,
                                "headRepositoryOwner": {"login": "o"},
                                "headRepository": {"name": "r"},
                                "baseRefName": "main",
                                "headRefName": "common-fanout/sync",
                                "headRefOid": "sha1",
                            }
                        ]
                    ),
                    stderr="",
                )
            if cmd[:3] == ["gh", "pr", "edit"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:3] == ["gh", "pr", "merge"] and "--auto" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="Pull request is in clean status"
                )
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected command: {cmd}")

        pr_number = fanout.open_or_update_fanout_pr(
            tmp_path,
            "o/r",
            bumps,
            [Path("examples/generic-s3/pyproject.toml")],
            {"common-python": "0.3.2"},
            run_cmd=fake_run,
        )
        assert pr_number == 99
        assert any(cmd[:4] == ["gh", "pr", "edit", "99"] for cmd in calls)
        merge_cmds = [cmd for cmd in calls if cmd[:4] == ["gh", "pr", "merge", "99"]]
        assert len(merge_cmds) == 2
        assert any("--auto" in cmd for cmd in merge_cmds)
        assert any("--auto" not in cmd for cmd in merge_cmds)
        for cmd in merge_cmds:
            assert cmd[cmd.index("--match-head-commit") + 1] == "sha1"

    @pytest.mark.parametrize(
        "foreign_pr",
        [
            pytest.param(
                {
                    "number": 777,
                    "url": "https://github.com/o/r/pull/777",
                    "isCrossRepository": True,
                    "headRepositoryOwner": {"login": "attacker"},
                    "headRepository": {"name": "r"},
                    "baseRefName": "main",
                    "headRefName": "common-fanout/sync",
                    "headRefOid": "evilsha",
                },
                id="fork-cross-repo",
            ),
            pytest.param(
                {
                    "number": 777,
                    "url": "https://github.com/o/r/pull/777",
                    "isCrossRepository": True,
                    "headRepositoryOwner": {"login": "o"},
                    "headRepository": {"name": "r"},
                    "baseRefName": "main",
                    "headRefName": "common-fanout/sync",
                    "headRefOid": "evilsha",
                },
                id="is-cross-repository-true",
            ),
            pytest.param(
                {
                    "number": 777,
                    "url": "https://github.com/o/r/pull/777",
                    "isCrossRepository": False,
                    "headRepositoryOwner": {"login": "attacker"},
                    "headRepository": {"name": "r"},
                    "baseRefName": "main",
                    "headRefName": "common-fanout/sync",
                    "headRefOid": "evilsha",
                },
                id="mismatched-head-owner",
            ),
            pytest.param(
                {
                    "number": 777,
                    "url": "https://github.com/o/r/pull/777",
                    "isCrossRepository": False,
                    "headRepositoryOwner": {"login": "o"},
                    "headRepository": {"name": "other-repo"},
                    "baseRefName": "main",
                    "headRefName": "common-fanout/sync",
                    "headRefOid": "evilsha",
                },
                id="mismatched-head-repo",
            ),
            pytest.param(
                {
                    "number": 777,
                    "url": "https://github.com/o/r/pull/777",
                    "isCrossRepository": False,
                    "headRepositoryOwner": {"login": "o"},
                    "headRepository": {"name": "r"},
                    "baseRefName": "release-v1",
                    "headRefName": "common-fanout/sync",
                    "headRefOid": "evilsha",
                },
                id="mismatched-base-branch",
            ),
            pytest.param(
                {
                    "number": 777,
                    "url": "https://github.com/o/r/pull/777",
                    "isCrossRepository": False,
                    "headRepositoryOwner": None,
                    "headRepository": None,
                    "baseRefName": "main",
                    "headRefName": "common-fanout/sync",
                    "headRefOid": "evilsha",
                },
                id="deleted-fork-missing-repo-metadata",
            ),
        ],
    )
    def test_open_or_update_fanout_pr_ignores_fork_and_mismatched_prs(
        self, tmp_path: Path, foreign_pr: dict[str, Any]
    ) -> None:
        target = tmp_path / "examples" / "generic-s3" / "pyproject.toml"
        target.parent.mkdir(parents=True)
        target.write_text('dependencies = ["grafana-cloud-common>=0.3.2"]\n', encoding="utf-8")
        bumps = [
            fanout.BumpResult(
                example="generic-s3",
                component="common-python",
                target_version="0.3.2",
                previous_spec="grafana-cloud-common>=0.3.1",
                new_spec="grafana-cloud-common>=0.3.2",
                manifest_path=Path("examples/generic-s3/pyproject.toml"),
            )
        ]

        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[:3] == ["git", "rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="deadbeef\n", stderr="")
            if cmd[:3] == ["git", "rev-parse", "HEAD^{tree}"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="tree0\n", stderr="")
            if cmd[:4] == ["gh", "api", "--method", "POST"]:
                endpoint = cmd[4]
                if endpoint.endswith("/git/commits"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="commit1\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="sha1\n", stderr="")
            if cmd[:4] == ["gh", "api", "--method", "PATCH"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:2] == ["gh", "api"] and "/git/ref/heads/" in cmd[2]:
                return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
            if cmd[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps([foreign_pr]), stderr=""
                )
            if cmd[:3] == ["gh", "pr", "create"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="https://github.com/o/r/pull/412\n", stderr=""
                )
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected command: {cmd}")

        pr_number = fanout.open_or_update_fanout_pr(
            tmp_path,
            "o/r",
            bumps,
            [Path("examples/generic-s3/pyproject.toml")],
            {"common-python": "0.3.2"},
            run_cmd=fake_run,
        )
        assert pr_number == 412
        assert not any(cmd[:3] == ["gh", "pr", "edit"] for cmd in calls)
        assert not any(cmd[:4] == ["gh", "pr", "merge", "777"] for cmd in calls)
        assert any(cmd[:3] == ["gh", "pr", "create"] for cmd in calls)
        assert any(
            cmd
            == [
                "gh",
                "pr",
                "merge",
                "412",
                "--repo",
                "o/r",
                "--auto",
                "--squash",
                "--match-head-commit",
                "commit1",
            ]
            for cmd in calls
        )

    def test_open_or_update_fanout_pr_skips_fork_pr_to_update_same_repo_pr(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "examples" / "generic-s3" / "pyproject.toml"
        target.parent.mkdir(parents=True)
        target.write_text('dependencies = ["grafana-cloud-common>=0.3.2"]\n', encoding="utf-8")
        bumps = [
            fanout.BumpResult(
                example="generic-s3",
                component="common-python",
                target_version="0.3.2",
                previous_spec="grafana-cloud-common>=0.3.1",
                new_spec="grafana-cloud-common>=0.3.2",
                manifest_path=Path("examples/generic-s3/pyproject.toml"),
            )
        ]

        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[:3] == ["git", "rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="deadbeef\n", stderr="")
            if cmd[:3] == ["git", "rev-parse", "HEAD^{tree}"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="tree0\n", stderr="")
            if cmd[:4] == ["gh", "api", "--method", "POST"]:
                endpoint = cmd[4]
                if endpoint.endswith("/git/commits"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="commit1\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="sha1\n", stderr="")
            if cmd[:4] == ["gh", "api", "--method", "PATCH"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:2] == ["gh", "api"] and "/git/ref/heads/" in cmd[2]:
                return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
            if cmd[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        [
                            {
                                "number": 777,
                                "url": "https://github.com/o/r/pull/777",
                                "isCrossRepository": True,
                                "headRepositoryOwner": {"login": "attacker"},
                                "headRepository": {"name": "r"},
                                "baseRefName": "main",
                                "headRefName": "common-fanout/sync",
                                "headRefOid": "evilsha",
                            },
                            {
                                "number": 99,
                                "url": "https://github.com/o/r/pull/99",
                                "isCrossRepository": False,
                                "headRepositoryOwner": {"login": "o"},
                                "headRepository": {"name": "r"},
                                "baseRefName": "main",
                                "headRefName": "common-fanout/sync",
                                "headRefOid": "commit1",
                            },
                        ]
                    ),
                    stderr="",
                )
            if cmd[:3] == ["gh", "pr", "edit"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected command: {cmd}")

        pr_number = fanout.open_or_update_fanout_pr(
            tmp_path,
            "o/r",
            bumps,
            [Path("examples/generic-s3/pyproject.toml")],
            {"common-python": "0.3.2"},
            run_cmd=fake_run,
        )
        assert pr_number == 99
        assert not any(cmd[:3] == ["gh", "pr", "create"] for cmd in calls)
        assert not any(cmd[:4] == ["gh", "pr", "edit", "777"] for cmd in calls)
        assert not any(cmd[:4] == ["gh", "pr", "merge", "777"] for cmd in calls)
        assert any(cmd[:4] == ["gh", "pr", "edit", "99"] for cmd in calls)
        assert any(
            cmd
            == [
                "gh",
                "pr",
                "merge",
                "99",
                "--repo",
                "o/r",
                "--auto",
                "--squash",
                "--match-head-commit",
                "commit1",
            ]
            for cmd in calls
        )

    def test_bundle_manifest_records_vendored_common_python_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        modules_dir = tmp_path / "common-modules"
        modules_dir.mkdir()
        (tmp_path / "common" / "python").mkdir(parents=True)
        (tmp_path / "common" / "python" / "pyproject.toml").write_text(
            '[project]\nname = "grafana-cloud-common"\nversion = "0.3.1"\n', encoding="utf-8"
        )
        example_dir = tmp_path / "an-example"
        for sub, name, content in (
            ("src/an_example", "handler.py", "def lambda_handler(e, c): return {}\n"),
            ("terraform", "main.tf", ""),
            ("cloudformation", "template.yaml", "Resources: {}\n"),
        ):
            target = example_dir / sub / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        (example_dir / "README.md").write_text("# Example\n", encoding="utf-8")
        (example_dir / "pyproject.toml").write_text(
            '[project]\nname = "an-example"\nversion = "0.1.0"\n', encoding="utf-8"
        )
        manifest: dict[str, Any] = {
            "name": "an-example",
            "status": "alpha",
            "deliverable": "lambda-zip",
            "runtime": {"identifier": "python3.15", "architecture": "arm64"},
            "lambda": {"handler": "an_example.handler.lambda_handler", "package_root": "src"},
            "iac": {"terraform": "terraform", "cloudformation": "cloudformation/template.yaml"},
        }
        (tmp_path / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
        monkeypatch.setattr(packager, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(packager, "_install_third_party", lambda _ex, _dir: None)
        monkeypatch.setattr(packager, "COMMON_TF_MODULES", modules_dir)

        archive = packager.package(packager.Example(example_dir, manifest), tmp_path / "dist")
        with zipfile.ZipFile(archive) as handle:
            packaged_manifest = json.loads(handle.read("an-example-0.1.0/MANIFEST.json"))
        assert packaged_manifest["vendored_common"] == {"grafana-cloud-common": "0.3.1"}
