# Changelog

## [0.3.3](https://github.com/rknightion/grafana-cloud-reference-examples/compare/common-python-v0.3.2...common-python-v0.3.3) (2026-12-29)


### Bug fixes

* handle EventBridge object notifications delivered through SQS ([#385](https://github.com/rknightion/grafana-cloud-reference-examples/issues/385)) ([bde0499](https://github.com/rknightion/grafana-cloud-reference-examples/commit/bde049906afd23b43b7fdc3df821d28ed242036f))

## [0.3.2](https://github.com/rknightion/grafana-cloud-reference-examples/compare/common-python-v0.3.1...common-python-v0.3.2) (2026-12-27)


### Bug fixes

* classify failed object deliveries without echoing payloads ([#316](https://github.com/rknightion/grafana-cloud-reference-examples/issues/316)) ([0aef219](https://github.com/rknightion/grafana-cloud-reference-examples/commit/0aef219ad8d4cc2d958d8fbbf5819c1438f02a0b))
* **common:** force credential refresh on Loki 401/403 retry after secret rotation ([#345](https://github.com/rknightion/grafana-cloud-reference-examples/issues/345)) ([b8ab63a](https://github.com/rknightion/grafana-cloud-reference-examples/commit/b8ab63a9c097193c7a9dde842e5f986065ee52f3))
* **credentials:** accept access_policy_token in Python and Node.js secret parsers ([#333](https://github.com/rknightion/grafana-cloud-reference-examples/issues/333)) ([b8f2713](https://github.com/rknightion/grafana-cloud-reference-examples/commit/b8f2713ca2d38cbf5cbe20e6134574a50d807d66))
* signal direct object delivery failures and accept setup events ([#313](https://github.com/rknightion/grafana-cloud-reference-examples/issues/313)) ([96a03eb](https://github.com/rknightion/grafana-cloud-reference-examples/commit/96a03eb38796fe55b98553370fefdce4bbcdf7bc))

## [0.3.1](https://github.com/rknightion/grafana-cloud-reference-examples/compare/common-python-v0.3.0...common-python-v0.3.1) (2026-12-26)


### Bug fixes

* apply configurable line limits in both streaming readers ([#276](https://github.com/rknightion/grafana-cloud-reference-examples/issues/276)) ([409e8c6](https://github.com/rknightion/grafana-cloud-reference-examples/commit/409e8c6ce6a2078d387eb34fded4463fcca830a1))

## [0.3.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/common-python-v0.2.0...common-python-v0.3.0) (2026-12-09)


### ⚠ BREAKING CHANGES

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142))
* docdb-connection-attribution now accepts only python3.15, because its bundled compiled wheels are built for that version.

### Features

* move the examples to python 3.15 ([#87](https://github.com/rknightion/grafana-cloud-reference-examples/issues/87)) ([3ba061d](https://github.com/rknightion/grafana-cloud-reference-examples/commit/3ba061d56828a844f7f4009f2d1c2edf7ee24f63))


### Bug fixes

* require python 3.15 for examples and tooling ([#142](https://github.com/rknightion/grafana-cloud-reference-examples/issues/142)) ([aff0ee7](https://github.com/rknightion/grafana-cloud-reference-examples/commit/aff0ee7ae94828047dc06ec01e0867bd3405f636))

## [0.2.0](https://github.com/rknightion/grafana-cloud-reference-examples/compare/common-python-v0.1.0...common-python-v0.2.0) (2026-10-08)


### Features

* **common-python:** sample DEBUG logging per invocation ([81ce639](https://github.com/rknightion/grafana-cloud-reference-examples/commit/81ce639c2eaf95d308ad6fba9c01532ed7c42f67))
* scaffold the repository with the generic-s3 example ([42f83c1](https://github.com/rknightion/grafana-cloud-reference-examples/commit/42f83c1c979538dec45c461a3d1079bc39f113c1))
