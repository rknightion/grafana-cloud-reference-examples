# Changelog

## [0.4.7](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.4.6...generic-s3-v0.4.7) (2026-12-30)


### Bug fixes

* preserve delimited overflow fields and validate notification updates ([#420](https://github.com/rknightion/grafana-cloud-reference-examples/issues/420)) ([3efb425](https://github.com/rknightion/grafana-cloud-reference-examples/commit/3efb425d8bf09d02a081341c798ecacf54868d6d))

## [0.4.6](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.4.5...generic-s3-v0.4.6) (2026-12-29)


### Bug fixes

* preserve integer epoch milliseconds in Generic S3 delivery ([#412](https://github.com/rknightion/grafana-cloud-reference-examples/issues/412)) ([8e0621a](https://github.com/rknightion/grafana-cloud-reference-examples/commit/8e0621ae22155b1078cac874df73b17647ae2da2))

## [0.4.5](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.4.4...generic-s3-v0.4.5) (2026-12-29)


### Bug fixes

* keep integer epoch microseconds exact in the S3 handler ([#407](https://github.com/rknightion/grafana-cloud-reference-examples/issues/407)) ([27389c5](https://github.com/rknightion/grafana-cloud-reference-examples/commit/27389c5da949ddc7ba7d644b029e2e011aeaacd6))

## [0.4.4](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.4.3...generic-s3-v0.4.4) (2026-12-29)


### Bug fixes

* preserve fractional event timestamps in the S3 handler ([#401](https://github.com/rknightion/grafana-cloud-reference-examples/issues/401)) ([8a92a07](https://github.com/rknightion/grafana-cloud-reference-examples/commit/8a92a072867cbc19fd3360d6bfde7bf21b37d364))
* track shared Terraform changes in the examples that vendor them ([#402](https://github.com/rknightion/grafana-cloud-reference-examples/issues/402)) ([912ab7f](https://github.com/rknightion/grafana-cloud-reference-examples/commit/912ab7ff1067586a94370abb2e099cbe286a6e99))

## [0.4.3](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.4.2...generic-s3-v0.4.3) (2026-12-29)


### Bug fixes

* preserve case in custom S3 timestamp formats ([#390](https://github.com/rknightion/grafana-cloud-reference-examples/issues/390)) ([c3866cb](https://github.com/rknightion/grafana-cloud-reference-examples/commit/c3866cb54a2c1612c2cf762e8e3ad17d666c0a5d))
* require the supported AWS provider in Terraform bundles ([#395](https://github.com/rknightion/grafana-cloud-reference-examples/issues/395)) ([7b16b51](https://github.com/rknightion/grafana-cloud-reference-examples/commit/7b16b5105cefecdd3064fec9f8213a467b552861))

## [0.4.2](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.4.1...generic-s3-v0.4.2) (2026-12-29)


### Dependencies

* vendor common-python 0.3.3 ([#389](https://github.com/rknightion/grafana-cloud-reference-examples/issues/389)) ([f0b9a5d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/f0b9a5db31bf7bcc64f241770948cb0eebddc80a))

## [0.4.1](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.4.0...generic-s3-v0.4.1) (2026-12-27)


### Dependencies

* vendor common-python 0.3.2 ([#360](https://github.com/rknightion/grafana-cloud-reference-examples/issues/360)) ([a879015](https://github.com/rknightion/grafana-cloud-reference-examples/commit/a8790153acbffd40c9cdcd05ea43a010ee1eb9e7))

## [0.4.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.3.2...generic-s3-v0.4.0) (2026-12-27)


### Features

* **release:** fan out shared common library releases to example bundles ([#352](https://github.com/rknightion/grafana-cloud-reference-examples/issues/352)) ([ff0b4a1](https://github.com/rknightion/grafana-cloud-reference-examples/commit/ff0b4a14b0eaa650c72e562449171072cce7846f))


### Bug fixes

* classify failed object deliveries without echoing payloads ([#316](https://github.com/rknightion/grafana-cloud-reference-examples/issues/316)) ([0aef219](https://github.com/rknightion/grafana-cloud-reference-examples/commit/0aef219ad8d4cc2d958d8fbbf5819c1438f02a0b))

## [0.3.2](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.3.1...generic-s3-v0.3.2) (2026-12-26)


### Bug fixes

* align the S3 queue visibility and alarm defaults ([#297](https://github.com/rknightion/grafana-cloud-reference-examples/issues/297)) ([ab9baf7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/ab9baf7f0da8577e6fccda899dca01431dde5a0f))
* signal direct object delivery failures and accept setup events ([#313](https://github.com/rknightion/grafana-cloud-reference-examples/issues/313)) ([96a03eb](https://github.com/rknightion/grafana-cloud-reference-examples/commit/96a03eb38796fe55b98553370fefdce4bbcdf7bc))

## [0.3.1](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.3.0...generic-s3-v0.3.1) (2026-12-26)


### Bug fixes

* align onboarding guides, starter inputs and dashboard imports ([#274](https://github.com/rknightion/grafana-cloud-reference-examples/issues/274)) ([2a20352](https://github.com/rknightion/grafana-cloud-reference-examples/commit/2a2035233b73dc99332ae4a85524895be0bc0794))

## [0.3.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.2.0...generic-s3-v0.3.0) (2026-12-09)


### ⚠ BREAKING CHANGES

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142))
* docdb-connection-attribution now accepts only python3.15, because its bundled compiled wheels are built for that version.

### Features

* move the examples to python 3.15 ([#87](https://github.com/rknightion/grafana-cloud-reference-examples/issues/87)) ([3ba061d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/3ba061d56828a844f7f4009f2d1c2edf7ee24f63))


### Bug fixes

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142)) ([aff0ee7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/aff0ee7ae94828047dc06ec01e0867bd3405f636))

## [0.2.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/generic-s3-v0.1.0...generic-s3-v0.2.0) (2026-10-08)


### Features

* **generic-s3:** expose LOG_DEBUG_SAMPLE_RATE ([2ed661b](https://github.com/rknightion/grafana-cloud-reference-examples/commit/2ed661b02f79dc22da3848c785729228396ef93c))
* scaffold the repository with the generic-s3 example ([42f83c1](https://github.com/rknightion/grafana-cloud-reference-examples/commit/42f83c1c979538dec45c461a3d1079bc39f113c1))


### Bug fixes

* **generic-s3:** omit the Filter key when no notification filter is set ([dc09bcc](https://github.com/rknightion/grafana-cloud-reference-examples/commit/dc09bcc3161141979c69f90da24eb9ff83872a23))


### Documentation

* make the example READMEs customer-consumable, and check the shape ([b4176a5](https://github.com/rknightion/grafana-cloud-reference-examples/commit/b4176a575e237b4f282cda528479a89d4cba294e))
