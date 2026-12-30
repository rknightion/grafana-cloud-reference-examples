# Changelog

## [0.5.4](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.5.3...adobe-aem-v0.5.4) (2026-12-30)


### Bug fixes

* preserve delimited overflow fields and validate notification updates ([#420](https://github.com/rknightion/grafana-cloud-reference-examples/issues/420)) ([3efb425](https://github.com/rknightion/grafana-cloud-reference-examples/commit/3efb425d8bf09d02a081341c798ecacf54868d6d))

## [0.5.3](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.5.2...adobe-aem-v0.5.3) (2026-12-29)


### Bug fixes

* track shared Terraform changes in the examples that vendor them ([#402](https://github.com/rknightion/grafana-cloud-reference-examples/issues/402)) ([912ab7f](https://github.com/rknightion/grafana-cloud-reference-examples/commit/912ab7ff1067586a94370abb2e099cbe286a6e99))

## [0.5.2](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.5.1...adobe-aem-v0.5.2) (2026-12-29)


### Bug fixes

* require the supported AWS provider in Terraform bundles ([#395](https://github.com/rknightion/grafana-cloud-reference-examples/issues/395)) ([7b16b51](https://github.com/rknightion/grafana-cloud-reference-examples/commit/7b16b5105cefecdd3064fec9f8213a467b552861))

## [0.5.1](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.5.0...adobe-aem-v0.5.1) (2026-12-29)


### Dependencies

* vendor common-python 0.3.3 ([#389](https://github.com/rknightion/grafana-cloud-reference-examples/issues/389)) ([f0b9a5d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/f0b9a5db31bf7bcc64f241770948cb0eebddc80a))

## [0.5.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.4.3...adobe-aem-v0.5.0) (2026-12-27)


### Features

* **release:** fan out shared common library releases to example bundles ([#352](https://github.com/rknightion/grafana-cloud-reference-examples/issues/352)) ([ff0b4a1](https://github.com/rknightion/grafana-cloud-reference-examples/commit/ff0b4a14b0eaa650c72e562449171072cce7846f))


### Dependencies

* vendor common-python 0.3.2 ([#360](https://github.com/rknightion/grafana-cloud-reference-examples/issues/360)) ([a879015](https://github.com/rknightion/grafana-cloud-reference-examples/commit/a8790153acbffd40c9cdcd05ea43a010ee1eb9e7))

## [0.4.3](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.4.2...adobe-aem-v0.4.3) (2026-12-27)


### Bug fixes

* **aem:** align dashboard import docs and aem_env_id first-run prerequisites ([#354](https://github.com/rknightion/grafana-cloud-reference-examples/issues/354)) ([b379b57](https://github.com/rknightion/grafana-cloud-reference-examples/commit/b379b57544d17f27902de20795ded8d1ebf02b13))
* classify failed object deliveries without echoing payloads ([#316](https://github.com/rknightion/grafana-cloud-reference-examples/issues/316)) ([0aef219](https://github.com/rknightion/grafana-cloud-reference-examples/commit/0aef219ad8d4cc2d958d8fbbf5819c1438f02a0b))
* **conformance:** validate example README relative links against packaged bundle files ([#340](https://github.com/rknightion/grafana-cloud-reference-examples/issues/340)) ([b5126b1](https://github.com/rknightion/grafana-cloud-reference-examples/commit/b5126b1d38ad1dfa41af7e4fbce8c44e62667750))

## [0.4.2](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.4.1...adobe-aem-v0.4.2) (2026-12-26)


### Bug fixes

* align the S3 queue visibility and alarm defaults ([#297](https://github.com/rknightion/grafana-cloud-reference-examples/issues/297)) ([ab9baf7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/ab9baf7f0da8577e6fccda899dca01431dde5a0f))


### Documentation

* clarify log transformation settings in both AEM guides ([#305](https://github.com/rknightion/grafana-cloud-reference-examples/issues/305)) ([adb5b91](https://github.com/rknightion/grafana-cloud-reference-examples/commit/adb5b914bcee88e3d3648a423b3b6b8b64821d0d))

## [0.4.1](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.4.0...adobe-aem-v0.4.1) (2026-12-26)


### Bug fixes

* align onboarding guides, starter inputs and dashboard imports ([#274](https://github.com/rknightion/grafana-cloud-reference-examples/issues/274)) ([2a20352](https://github.com/rknightion/grafana-cloud-reference-examples/commit/2a2035233b73dc99332ae4a85524895be0bc0794))

## [0.4.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.3.0...adobe-aem-v0.4.0) (2026-12-11)


### ⚠ BREAKING CHANGES

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142))
* docdb-connection-attribution now accepts only python3.15, because its bundled compiled wheels are built for that version.

### Features

* move the examples to python 3.15 ([#87](https://github.com/rknightion/grafana-cloud-reference-examples/issues/87)) ([3ba061d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/3ba061d56828a844f7f4009f2d1c2edf7ee24f63))


### Bug fixes

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142)) ([aff0ee7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/aff0ee7ae94828047dc06ec01e0867bd3405f636))

## [0.3.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.2.0...adobe-aem-v0.3.0) (2026-10-08)


### Features

* **adobe-aem:** expose LOG_DEBUG_SAMPLE_RATE ([671a1d7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/671a1d7b72ccaaa5b21a50fc4d6c9920f81be252))

## [0.2.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/adobe-aem-v0.1.0...adobe-aem-v0.2.0) (2026-09-11)


### Features

* **adobe-aem:** ship Adobe Experience Manager Cloud Service logs to Loki ([29a141e](https://github.com/rknightion/grafana-cloud-reference-examples/commit/29a141ee26ff2761bbc8d11903f4ee6b93357071))


### Documentation

* make the example READMEs customer-consumable, and check the shape ([b4176a5](https://github.com/rknightion/grafana-cloud-reference-examples/commit/b4176a575e237b4f282cda528479a89d4cba294e))
