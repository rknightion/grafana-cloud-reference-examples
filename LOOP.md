# Loop: grafana-cloud-reference-examples
tier: routine
gate: just check
ci-required: ci-success, pr-metadata-success
grafana-stack: none
tracker: github
landing: pr

Public repository: no credential, stack, org or tenant ID, email, public IP or internal hostname in
any tracked file or loop artifact. Nothing here deploys; customers download and deploy the examples.
The gate is `just check` plus `just package-all`, the same as CI's `ci-success`: an example that
does not package is not done even when checks pass.

The tracker working model is `~/repos/agent-docs/docs/github-tracker.md` (maintainers only).

## Queue

- A queue row names the issue as `#N`. A legacy board id (`GRE-0001`) resolves with `just issue <ID>`;
  `.github/tracker/id-map.json` is the map.

## Credentials

- None held by the loop.

## Traps

- `common/` is shared by consuming examples, so a `common-python` or `common-nodejs` release fans
  out as a dependency bump on every consumer.

## Mutexes

- Each directory under `examples/` is an independently releasable unit and its own lane: two lanes
  never edit the same example.
- `common/` is its own lane and lands before any example lane that depends on it.
- Packaging, release and conformance machinery (`tools/`, `scripts/`, `release-please-config.json`)
  belongs to one lane at a time.

## Lane brief

Anything found but out of scope becomes an issue (the root files it with `just tracker create`), not a note in a return.
