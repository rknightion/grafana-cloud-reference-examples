"""Exercise the bundle verifier with a deployable handler and a broken copy."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "verify_bundle.py"


@pytest.mark.parametrize("broken", [False, True], ids=["intact", "missing-dependency"])
def test_verify_bundle_imports_only_packaged_code(tmp_path: Path, broken: bool) -> None:
    example = tmp_path / "examples" / "demo"
    example.mkdir(parents=True)
    (example / "example.yaml").write_text("lambda: {}\n", encoding="utf-8")
    # A missing dependency must fail even if available to the verifier itself.
    ambient = tmp_path / "ambient"
    ambient.mkdir()
    (ambient / "demo_dependency.py").write_text("VALUE = 1\n", encoding="utf-8")

    deployment = io.BytesIO()
    with zipfile.ZipFile(deployment, "w") as handle:
        handle.writestr(
            "demo_handler.py", "from demo_dependency import VALUE\ndef handle(): pass\n"
        )
        if not broken:
            handle.write(ambient / "demo_dependency.py", "demo_dependency.py")

    name = "demo-1.0.0"
    (tmp_path / f"{name}-lambda.zip").write_bytes(deployment.getvalue())
    bundle = tmp_path / f"{name}.zip"
    with zipfile.ZipFile(bundle, "w") as handle:
        handle.writestr(
            f"{name}/MANIFEST.json",
            json.dumps({"example": "demo", "handler": "demo_handler.handle"}),
        )
        handle.writestr(f"{name}/lambda.zip", deployment.getvalue())
        handle.writestr(f"{name}/terraform/lambda.zip", deployment.getvalue())
        handle.writestr(f"{name}/terraform/main.tf", "# synthetic root module\n")

    # Keep the import check runnable without providers or Terraform installed.
    terraform = tmp_path / "terraform"
    terraform.write_text(
        '#!/bin/sh\nset -eu\n[ -f "${1#-chdir=}/main.tf" ]\nprintf "%s\\n" "$2"\n',
        encoding="utf-8",
    )
    terraform.chmod(0o700)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(bundle)],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}{os.pathsep}{os.defpath}", "PYTHONPATH": str(ambient)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert "init\nvalidate\nImporting demo_handler.handle" in result.stdout
    if broken:
        assert result.returncode != 0
        assert "ModuleNotFoundError: No module named 'demo_dependency'" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
