# Changelog

## [0.5.4](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.5.3...docdb-connection-attribution-v0.5.4) (2026-12-29)


### Bug fixes

* track shared Terraform changes in the examples that vendor them ([#402](https://github.com/rknightion/grafana-cloud-reference-examples/issues/402)) ([912ab7f](https://github.com/rknightion/grafana-cloud-reference-examples/commit/912ab7ff1067586a94370abb2e099cbe286a6e99))

## [0.5.3](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.5.2...docdb-connection-attribution-v0.5.3) (2026-12-29)


### Bug fixes

* require the supported AWS provider in Terraform bundles ([#395](https://github.com/rknightion/grafana-cloud-reference-examples/issues/395)) ([7b16b51](https://github.com/rknightion/grafana-cloud-reference-examples/commit/7b16b5105cefecdd3064fec9f8213a467b552861))

## [0.5.2](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.5.1...docdb-connection-attribution-v0.5.2) (2026-12-29)


### Dependencies

* vendor common-python 0.3.3 ([#389](https://github.com/rknightion/grafana-cloud-reference-examples/issues/389)) ([f0b9a5d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/f0b9a5db31bf7bcc64f241770948cb0eebddc80a))

## [0.5.1](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.5.0...docdb-connection-attribution-v0.5.1) (2026-12-27)


### Dependencies

* vendor common-python 0.3.2 ([#360](https://github.com/rknightion/grafana-cloud-reference-examples/issues/360)) ([a879015](https://github.com/rknightion/grafana-cloud-reference-examples/commit/a8790153acbffd40c9cdcd05ea43a010ee1eb9e7))

## [0.5.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.4.2...docdb-connection-attribution-v0.5.0) (2026-12-27)


### ⚠ BREAKING CHANGES

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142))
* docdb-connection-attribution now accepts only python3.15, because its bundled compiled wheels are built for that version.

### Features

* **docdb-connection-attribution:** expose LOG_DEBUG_SAMPLE_RATE ([550f9e0](https://github.com/rknightion/grafana-cloud-reference-examples/commit/550f9e05f2c73bfd948a23353af106aad1449464))
* **docdb-connection-attribution:** initial release ([89d90ac](https://github.com/rknightion/grafana-cloud-reference-examples/commit/89d90acfc93ecd6ebf48465084781620fa487aa0))
* **docdb-connection-attribution:** split connections by active/idle state and by role ([61bca04](https://github.com/rknightion/grafana-cloud-reference-examples/commit/61bca04cc13227e1655f4e75bf5503dc4902bc36))
* move the examples to python 3.15 ([#87](https://github.com/rknightion/grafana-cloud-reference-examples/issues/87)) ([3ba061d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/3ba061d56828a844f7f4009f2d1c2edf7ee24f63))
* **release:** fan out shared common library releases to example bundles ([#352](https://github.com/rknightion/grafana-cloud-reference-examples/issues/352)) ([ff0b4a1](https://github.com/rknightion/grafana-cloud-reference-examples/commit/ff0b4a14b0eaa650c72e562449171072cce7846f))


### Bug fixes

* align onboarding guides, starter inputs and dashboard imports ([#274](https://github.com/rknightion/grafana-cloud-reference-examples/issues/274)) ([2a20352](https://github.com/rknightion/grafana-cloud-reference-examples/commit/2a2035233b73dc99332ae4a85524895be0bc0794))
* **conformance:** validate example README relative links against packaged bundle files ([#340](https://github.com/rknightion/grafana-cloud-reference-examples/issues/340)) ([b5126b1](https://github.com/rknightion/grafana-cloud-reference-examples/commit/b5126b1d38ad1dfa41af7e4fbce8c44e62667750))
* **docdb-audit:** bound audit reads and DynamoDB page writes to the export reserve ([#338](https://github.com/rknightion/grafana-cloud-reference-examples/issues/338)) ([ef4ca59](https://github.com/rknightion/grafana-cloud-reference-examples/commit/ef4ca592717d13fd09b62d650661a3a429aabf79))
* **docdb:** enforce minimum Lambda timeout above 12s reserve and arm64-only architecture agreement ([#328](https://github.com/rknightion/grafana-cloud-reference-examples/issues/328)) ([534aa5e](https://github.com/rknightion/grafana-cloud-reference-examples/commit/534aa5e9b6526a1ab6968592d7af36062f8a7297))
* preserve attribution progress and bound database polling ([#286](https://github.com/rknightion/grafana-cloud-reference-examples/issues/286)) ([1ab1dc9](https://github.com/rknightion/grafana-cloud-reference-examples/commit/1ab1dc9254d09438b3d231c54b08d7f29bc3941a))
* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142)) ([aff0ee7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/aff0ee7ae94828047dc06ec01e0867bd3405f636))

## [0.4.2](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.4.1...docdb-connection-attribution-v0.4.2) (2026-12-26)


### Bug fixes

* preserve attribution progress and bound database polling ([#286](https://github.com/rknightion/grafana-cloud-reference-examples/issues/286)) ([1ab1dc9](https://github.com/rknightion/grafana-cloud-reference-examples/commit/1ab1dc9254d09438b3d231c54b08d7f29bc3941a))

## [0.4.1](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.4.0...docdb-connection-attribution-v0.4.1) (2026-12-26)


### Bug fixes

* align onboarding guides, starter inputs and dashboard imports ([#274](https://github.com/rknightion/grafana-cloud-reference-examples/issues/274)) ([2a20352](https://github.com/rknightion/grafana-cloud-reference-examples/commit/2a2035233b73dc99332ae4a85524895be0bc0794))

## [0.4.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.3.0...docdb-connection-attribution-v0.4.0) (2026-12-11)


### ⚠ BREAKING CHANGES

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142))
* docdb-connection-attribution now accepts only python3.15, because its bundled compiled wheels are built for that version.

### Features

* move the examples to python 3.15 ([#87](https://github.com/rknightion/grafana-cloud-reference-examples/issues/87)) ([3ba061d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/3ba061d56828a844f7f4009f2d1c2edf7ee24f63))


### Bug fixes

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142)) ([aff0ee7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/aff0ee7ae94828047dc06ec01e0867bd3405f636))

## [0.3.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.2.0...docdb-connection-attribution-v0.3.0) (2026-10-08)


### Features

* **docdb-connection-attribution:** expose LOG_DEBUG_SAMPLE_RATE ([550f9e0](https://github.com/rknightion/grafana-cloud-reference-examples/commit/550f9e05f2c73bfd948a23353af106aad1449464))
* **docdb-connection-attribution:** split connections by active/idle state and by role ([61bca04](https://github.com/rknightion/grafana-cloud-reference-examples/commit/61bca04cc13227e1655f4e75bf5503dc4902bc36))

## [0.2.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/docdb-connection-attribution-v0.1.0...docdb-connection-attribution-v0.2.0) (2026-09-29)


### Features

* **docdb-connection-attribution:** initial release ([89d90ac](https://github.com/rknightion/grafana-cloud-reference-examples/commit/89d90acfc93ecd6ebf48465084781620fa487aa0))
