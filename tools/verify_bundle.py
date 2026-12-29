"""Smoke-check the built release archives through `just verify-bundles`."""

from __future__ import annotations

import argparse
import filecmp
import json
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path

import yaml

# Give the child only the ZIP contents, stdlib and, for examples that opt in,
# the same SDK modules the Lambda runtime provides. No workspace or site-packages.
IMPORT_HANDLER = """
import importlib
import io
import os
import ssl
import sys
import urllib.request
from pathlib import Path


def stub_docdb_cold_start():
    # The handler loads a secret and a CA bundle at import. Stub those two
    # responses, not the bundled SDK, PyMongo or application modules.
    import boto3
    from botocore.stub import Stubber

    sdk_client = boto3.client

    def client(service, **kwargs):
        result = sdk_client(service, **kwargs)
        if service == 'secretsmanager':
            stub = Stubber(result)
            stub.add_response(
                'get_secret_value',
                {'SecretString': '{"username":"smoke-test","password":"smoke-test"}'},
                {'SecretId': os.environ['DOCDB_CREDENTIALS_SECRET_ID']},
            )
            stub.activate()
        return result

    def ca_bundle(url, **kwargs):
        if url != os.environ['DOCDB_CA_BUNDLE_URL']:
            raise ValueError(f'unexpected request during handler import: {url}')
        # The import checks for a PEM header; it does not open a TLS connection.
        return io.BytesIO(ssl.DER_cert_to_PEM_cert(b'').encode('ascii'))

    boto3.client = client
    urllib.request.urlopen = ca_bundle


def no_network(event, args):
    if event.startswith('socket.'):
        raise RuntimeError('networking is disabled during Lambda handler import')


root = Path.cwd()
sys.path.insert(0, str(root))
if sys.argv[2]:
    sys.path.append(sys.argv[2])
sys.addaudithook(no_network)
if sys.argv[3] == 'docdb-connection-attribution':
    stub_docdb_cold_start()
module, _, symbol = sys.argv[1].rpartition('.')
loaded = importlib.import_module(module)
if not loaded.__file__ or not Path(loaded.__file__).resolve().is_relative_to(root):
    raise ImportError(f'{module} was not loaded from the deployment archive')
if not callable(getattr(loaded, symbol)):
    raise TypeError(f'{sys.argv[1]} is not callable')
"""


def verify_bundle(archive: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="gcre-verify-") as tmp:
        scratch = Path(tmp)
        with zipfile.ZipFile(archive) as handle:
            handle.extractall(scratch)
        bundle = scratch / archive.stem
        manifest = json.loads((bundle / "MANIFEST.json").read_text(encoding="utf-8"))
        terraform = bundle / "terraform"
        if not any(terraform.glob("*.tf")):
            raise ValueError("archive has no Terraform root module")

        deployment = bundle / "lambda.zip"
        standalone = archive.with_name(f"{archive.stem}-lambda.zip")
        if not all(
            filecmp.cmp(deployment, copy, shallow=False)
            for copy in (standalone, terraform / "lambda.zip")
        ):
            raise ValueError("standalone and packaged lambda.zip files must be identical")

        cmd = ["terraform", f"-chdir={terraform}"]
        subprocess.run([*cmd, "init", "-backend=false", "-input=false", "-no-color"], check=True)
        subprocess.run([*cmd, "validate", "-no-color"], check=True)

        settings = Path("examples") / manifest["example"] / "example.yaml"
        example = yaml.safe_load(settings.read_text(encoding="utf-8"))
        sdk = ""
        if example["lambda"].get("rely_on_runtime_aws_sdk", False):
            sdk_dir = scratch / "runtime-sdk"
            sdk_dir.mkdir()
            site = Path(sysconfig.get_path("purelib"))
            for module in (
                "boto3",
                "botocore",
                "dateutil",
                "jmespath",
                "s3transfer",
                "six.py",
                "urllib3",
            ):
                (sdk_dir / module).symlink_to(site / module)
            sdk = str(sdk_dir)

        code = scratch / "lambda"
        with zipfile.ZipFile(deployment) as handle:
            handle.extractall(code)
        handler = manifest["handler"]
        print(f"Importing {handler} from {archive.name}", flush=True)
        subprocess.run(
            [sys.executable, "-IS", "-c", IMPORT_HANDLER, handler, sdk, manifest["example"]],
            cwd=code,
            env={
                "HOME": tmp,
                "TMPDIR": tmp,
                "AWS_DEFAULT_REGION": "us-east-1",
                "AWS_EC2_METADATA_DISABLED": "true",
                "AWS_ACCESS_KEY_ID": "smoke-test",
                "AWS_SECRET_ACCESS_KEY": "smoke-test",
                "DOCDB_CLUSTER_ID": "smoke-test",
                "DOCDB_CREDENTIALS_SECRET_ID": "smoke-test",
                "DOCDB_CA_BUNDLE_URL": "https://ca.example.invalid",
                "ATTRIBUTION_TABLE": "smoke-test",
                "GRAFANA_CLOUD_OTLP_ENDPOINT": "https://otlp.example.invalid",
                "GRAFANA_CLOUD_LOKI_ENDPOINT": "https://logs.example.invalid",
                "GRAFANA_CLOUD_LOKI_TENANT_ID": "123456",
                "GRAFANA_CLOUD_CREDENTIALS_SECRET_ID": "smoke-test",
            },
            check=True,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", type=Path, nargs="*", help="defaults to all bundles in dist/")
    args = parser.parse_args()
    bundles = args.bundles or sorted(
        path for path in Path("dist").glob("*.zip") if not path.name.endswith("-lambda.zip")
    )
    if not bundles:
        parser.error("no release bundles found")
    for archive in bundles:
        print(f"Verifying {archive}", flush=True)
        try:
            verify_bundle(archive)
        except subprocess.CalledProcessError as exc:
            print(
                f"error: {archive}: validation subprocess exited {exc.returncode}", file=sys.stderr
            )
            return 1
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            print(f"error: {archive}: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
