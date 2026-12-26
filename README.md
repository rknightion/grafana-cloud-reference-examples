# Grafana Cloud reference examples

[![Documentation](https://img.shields.io/badge/docs-m7kni.io-00645c)](https://m7kni.io/grafana-cloud-reference-examples/)
[![CI](https://github.com/rknightion/grafana-cloud-reference-examples/actions/workflows/ci.yml/badge.svg)](https://github.com/rknightion/grafana-cloud-reference-examples/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/rknightion/grafana-cloud-reference-examples?label=latest%20release)](https://github.com/rknightion/grafana-cloud-reference-examples/releases)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/rknightion/grafana-cloud-reference-examples/badge)](https://scorecard.dev/viewer/?uri=github.com/rknightion/grafana-cloud-reference-examples)
[![Licence: Apache-2.0](https://img.shields.io/badge/licence-Apache--2.0-blue)](LICENSE)

Self-contained reference examples for shipping AWS logs and metrics into Grafana Cloud (Loki and
OTLP) and integrating Grafana Cloud with external products. Each example is built as one
downloadable zip containing the function code with vendored shared libraries, a Terraform root
module, an equivalent single-file CloudFormation template, and Grafana dashboards where applicable.

This is a personal reference repository meant to be read, forked and adapted - not an official
Grafana Labs product and not covered by a Grafana support agreement. Nothing here is deployed by
this repository itself; you deploy each example into your own account.

Full documentation is published at
[m7kni.io/grafana-cloud-reference-examples](https://m7kni.io/grafana-cloud-reference-examples/).

## Examples

| Example | What it does | Runtime | Status |
| --- | --- | --- | --- |
| [`adobe-aem`](examples/adobe-aem) | Adobe Experience Manager Cloud Service logs from S3 to Loki. Parses all seven AEM log types and ships two dashboards | `python3.15` | alpha |
| [`docdb-connection-attribution`](examples/docdb-connection-attribution) | Open Amazon DocumentDB connections attributed to the database user that opened them, as an OTLP gauge with a dashboard | `python3.15` | alpha |
| [`generic-s3`](examples/generic-s3) | Arbitrary files landing in an S3 bucket to Loki. Text, JSON Lines, JSON arrays or CSV, optionally gzipped | `python3.15` | alpha |

`just examples` prints this from the `example.yaml` manifests, which are the
source of truth; `just check` fails if this table drifts from them.

**Which one do you want?** If your data is AEM Cloud Service log forwarding, take
[`adobe-aem`](examples/adobe-aem) - it parses all seven log formats and ships two dashboards. For
anything else landing in S3, start from [`generic-s3`](examples/generic-s3) and add a parser. To
attribute idle and active Amazon DocumentDB connections to database users and roles, use
[`docdb-connection-attribution`](examples/docdb-connection-attribution).

## Architecture

Each release bundle deploys into your AWS account with either Terraform or CloudFormation, reads
Grafana Cloud credentials from AWS Secrets Manager at cold start, and includes dead-letter queue
and alarm guardrails where event-driven.

```mermaid
flowchart LR
    AEM["Adobe AEM Cloud Service (S3)"] --> L1["adobe-aem Lambda"]
    S3["Generic S3 bucket (text, JSONL, JSON, CSV, gzip)"] --> L2["generic-s3 Lambda"]
    DocDB["Amazon DocumentDB ($currentOp + audit logs)"] --> L3["docdb-connection-attribution Lambda"]

    SM["AWS Secrets Manager (CAP token + tenant id)"] -.-> L1
    SM -.-> L2
    SM -.-> L3

    L1 --> Loki["Grafana Cloud Loki (Push API)"]
    L2 --> Loki
    L3 --> OTLP["Grafana Cloud OTLP (Metrics)"]

    Loki --> Dash["Included Grafana dashboards"]
    OTLP --> Dash
```

### Included dashboards

Examples that extract structured fields or metrics ship importable Grafana dashboard JSON files
inside their release bundles. Below is the `docdb-connection-attribution` dashboard breaking down
active, idle and unattributed Amazon DocumentDB connections by database user and role:

![Amazon DocumentDB open connections attributed by database user and role in Grafana](docs/assets/screenshots/docdb-connection-attribution/01-dashboard-full.png)

## Quick start

Grab the latest bundle for the example you want from
[Releases](https://github.com/rknightion/grafana-cloud-reference-examples/releases). Tags are
per-example, so `generic-s3-v0.3.1` only ever changes `generic-s3`. <!-- x-release-please-version -->

<!-- x-release-please-start-version -->
```bash
# Download a self-contained example bundle (pick the tag you want from Releases)
gh release download generic-s3-v0.3.1 \
  --repo rknightion/grafana-cloud-reference-examples \
  --pattern 'generic-s3-0.3.1.zip'

unzip generic-s3-0.3.1.zip -d generic-s3 && cd generic-s3

# Deploy with Terraform (or use cloudformation/template.yaml with AWS CLI)
cd terraform
cp terraform.tfvars.example terraform.tfvars
$EDITOR terraform.tfvars
terraform init && terraform apply
```
<!-- x-release-please-end -->

Every bundle contains the function code, its vendored shared library (no Lambda layers or external
package registries required), a Terraform root module and an equivalent single-file CloudFormation
template. Pick one; they deploy the same resources.

<!-- x-release-please-start-version -->
```text
generic-s3-0.3.1.zip
├── README.md               prerequisites, deploy, verify, troubleshoot
├── lambda.zip              ready to upload, or let the IaC upload it
├── terraform/              root module + vendored modules/, no backend block
├── cloudformation/         one flat template.yaml + parameters.example.json
├── dashboards/             importable Grafana dashboards, where the example has them
├── MANIFEST.json           version, runtime, and the sha256 of lambda.zip
└── LICENSE
```
<!-- x-release-please-end -->

Every example README follows the same shape, so once you have deployed one the
next is familiar: what you need before you start, what it creates in your AWS
account, deploy it, **check it worked**, configuration, what it costs,
troubleshooting, limitations. `just check` enforces that shape.

You supply a Grafana Cloud tenant id and a Cloud Access Policy token scoped to what the example
writes (for example `logs:write` for Loki examples or `metrics:write` for OTLP metrics).
See [`docs/grafana-cloud-credentials.md`](docs/grafana-cloud-credentials.md).

## Working on this repository

```bash
just setup     # Python workspace, Node workspace, Terraform providers
just check     # the whole gate: fmt, lint, test, IaC validate, conformance
just package generic-s3
```

`just --list` shows everything. `AGENTS.md` (symlinked as `CLAUDE.md`) holds the conventions.

## Documentation

| Read this | Before |
| --- | --- |
| [`docs/adding-an-example.md`](docs/adding-an-example.md) | Creating a new example |
| [`docs/grafana-cloud-credentials.md`](docs/grafana-cloud-credentials.md) | Wiring auth, or diagnosing a 401 |
| [`docs/loki-ingestion.md`](docs/loki-ingestion.md) | Choosing labels, timestamps or batch sizes |
| [`docs/runtimes.md`](docs/runtimes.md) | Choosing or bumping a Lambda runtime |
| [`docs/otlp-vs-loki-push.md`](docs/otlp-vs-loki-push.md) | Proposing OTLP as an output |
| [`docs/architecture.md`](docs/architecture.md) | Changing the packaging, release or conformance machinery |

The shared pieces document themselves too:
[`common/python`](common/python), [`common/nodejs`](common/nodejs),
[`common/go`](common/go), [`common/terraform/modules`](common/terraform/modules),
[`common/cloudformation`](common/cloudformation).

## Licence

Apache 2.0. See [LICENSE](LICENSE).
