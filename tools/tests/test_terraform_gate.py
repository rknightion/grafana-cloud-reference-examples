"""Exercise the Terraform gate without downloading providers or running other checks."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from shutil import copyfile, which

JUSTFILE = Path(__file__).resolve().parents[2] / "justfile"


def test_check_rejects_invalid_terraform(tmp_path: Path) -> None:
    copyfile(JUSTFILE, tmp_path / "gate.just")
    (tmp_path / "justfile").write_text(
        'set allow-duplicate-recipes\nimport "gate.just"\n'
        "public-release-scan:\nfmt-check:\nlint:\ntypecheck:\ntest:\n",
        encoding="utf-8",
    )
    shared = tmp_path / "common/terraform/modules/fixture"
    example = tmp_path / "examples/fixture/terraform"
    for directory in (shared, example):
        directory.mkdir(parents=True)
        (directory / "versions.tf").touch()
    (example / "main.tf").write_text(
        'module "fixture" {\n  source = "../../../common/terraform/modules/fixture"\n}\n',
        encoding="utf-8",
    )

    just = which("just")
    assert just is not None, "just must be installed to run the Terraform gate test"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "TF_CLI_ARGS": "-no-color"}

    def run(recipe: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [just, recipe],
            cwd=tmp_path,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

    standalone = run("tf-validate")
    assert standalone.returncode == 0, standalone.stdout + standalone.stderr

    # The gate uses the modules already initialised by setup (or tf-validate).
    env["TF_CLI_ARGS_init"] = "-unexpected-second-init"
    valid = run("check")
    assert valid.returncode == 0, valid.stdout + valid.stderr

    (shared / "main.tf").write_text(
        'output "broken" {\n  value = local.not_declared\n}\n', encoding="utf-8"
    )
    invalid = run("check")
    assert invalid.returncode != 0, "just check accepted an undeclared Terraform local value"
    assert "Reference to undeclared local value" in invalid.stderr, invalid.stdout + invalid.stderr
