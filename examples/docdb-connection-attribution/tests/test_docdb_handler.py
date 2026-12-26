from __future__ import annotations

import importlib
import io
import json
import sys
from pathlib import Path
from threading import Event, Timer
from time import monotonic
from typing import Any

import boto3
import pytest
from docdb_connection_attribution import docdb, export
from docdb_fakes import FakeDynamoDB, FakeLogs, auth_event
from opentelemetry.sdk.metrics.export import Gauge, MetricExportResult, MetricsData
from pymongo.errors import NetworkTimeout


def test_slow_members_do_not_delay_healthy_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hanging = ("slow-one", "slow-two")
    healthy = ("healthy-one", "healthy-two")
    members = (*hanging, *healthy)
    blocked = Event()
    discovering_second = Event()
    started = {instance: Event() for instance in hanging}
    sent: list[tuple[float, MetricsData]] = []

    class Rds:
        def describe_db_clusters(self, **_: Any) -> dict[str, Any]:
            return {
                "DBClusters": [
                    {"DBClusterMembers": [{"DBInstanceIdentifier": name} for name in members]}
                ]
            }

        def describe_db_instances(self, *, DBInstanceIdentifier: str) -> dict[str, Any]:  # noqa: N803 - AWS SDK spelling
            if DBInstanceIdentifier == healthy[0]:
                discovering_second.wait(timeout=3)
            elif DBInstanceIdentifier == healthy[1]:
                discovering_second.set()
            return {
                "DBInstances": [
                    {"DBInstanceStatus": "available", "Endpoint": {"Address": DBInstanceIdentifier}}
                ]
            }

    class Secrets:
        def get_secret_value(self, *, SecretId: str) -> dict[str, str]:  # noqa: N803 - AWS SDK spelling
            value = (
                {"username": "test", "password": "fake"}
                if SecretId == "docdb-test"
                else {"tenant_id": "123456", "token": "fake"}
            )
            return {"SecretString": json.dumps(value)}

    class Mongo:
        def __init__(self, *, host: str, **_: Any) -> None:
            self.host = host
            self.admin = self

        def aggregate(self, _: Any) -> list[dict[str, Any]]:
            if self.host in started:
                started[self.host].set()
                blocked.wait(timeout=3)
                raise NetworkTimeout("simulated stall")
            return [{"client": "192.0.2.10:5000", "active": False}]

        def command(self, *_: Any) -> dict[str, Any]:
            return {"users": [{"user": "test", "roles": [{"role": "read", "db": "app"}]}]}

        def close(self) -> None:
            pass

    class Exporter:
        def __init__(self, **_: Any) -> None:
            pass

        def export(self, data: MetricsData) -> MetricExportResult:
            sent.append((monotonic(), data))
            return MetricExportResult.SUCCESS

        def shutdown(self) -> None:
            pass

    ddb = FakeDynamoDB()
    clients = {
        "logs": FakeLogs([[auth_event(name, "192.0.2.10:5000", "test", 1) for name in healthy]]),
        "dynamodb": ddb,
        "rds": Rds(),
        "secretsmanager": Secrets(),
    }
    monkeypatch.setattr(boto3, "client", lambda service, **_: clients[service])
    monkeypatch.setattr(docdb, "MongoClient", Mongo)
    monkeypatch.setattr(docdb.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(
        docdb.urllib.request, "urlopen", lambda *_, **__: io.BytesIO(b"BEGIN CERTIFICATE")
    )
    monkeypatch.setattr(export, "OTLPMetricExporter", Exporter)
    for name, value in {
        "DOCDB_CLUSTER_ID": "test-cluster",
        "DOCDB_CREDENTIALS_SECRET_ID": "docdb-test",
        "ATTRIBUTION_TABLE": "test-table",
        "GRAFANA_CLOUD_OTLP_ENDPOINT": "https://example.invalid",
        "GRAFANA_CLOUD_CREDENTIALS_SECRET_ID": "grafana-test",
        "GRAFANA_CLOUD_TENANT_ID": "123456",
    }.items():
        monkeypatch.setenv(name, value)
    module_name = "docdb_connection_attribution.handler"
    monkeypatch.delitem(sys.modules, module_name, raising=False)
    try:
        handler = importlib.import_module(module_name)
        monkeypatch.setattr(handler, "_EXPORT_RESERVE_MS", 400, raising=False)
        monkeypatch.setattr(handler, "_EXPORT_TIMEOUT_S", 0.1, raising=False)
        deadline = monotonic() + 1.5

        class Context:
            aws_request_id = "test"
            function_name = "test"
            function_version = "test"
            memory_limit_in_mb = "128"

            def get_remaining_time_in_millis(self) -> int:
                return int((deadline - monotonic()) * 1_000)

        def unblock() -> None:
            blocked.set()
            discovering_second.set()

        watchdog = Timer(2.0, unblock)
        watchdog.start()
        try:
            with pytest.raises(
                RuntimeError, match="could not list connections on slow-one, slow-two"
            ):
                handler.lambda_handler({}, Context())
        finally:
            unblock()
            watchdog.cancel()
            watchdog.join()
    finally:
        sys.modules.pop(module_name, None)

    assert all(event.is_set() for event in started.values())
    [(exported_at, metrics)] = sent
    assert exported_at < deadline, (
        "healthy members were not exported before the invocation deadline"
    )
    points = {
        (point.attributes["docdb.instance"], point.attributes["docdb.user"]): point.value
        for resource in metrics.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "docdb.connections.open" and isinstance(metric.data, Gauge)
        for point in metric.data.data_points
        if point.attributes is not None
    }
    assert points == {(instance, "test"): 1 for instance in healthy}
    assert "checkpoint" in ddb.items
