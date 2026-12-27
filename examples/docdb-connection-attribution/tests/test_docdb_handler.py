from __future__ import annotations

import importlib
import io
import json
import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Timer
from time import monotonic
from types import ModuleType
from typing import Any

import boto3
import pytest
from docdb_connection_attribution import docdb, export
from docdb_fakes import FakeDynamoDB, FakeLogs, auth_event
from opentelemetry.sdk.metrics.export import Gauge, MetricExportResult, MetricsData
from pymongo.errors import NetworkTimeout

from grafana_cloud_common import RetryableError


@contextmanager
def _load_handler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clients: Mapping[str, object],
    mongo: type[object],
    exporter: type[object],
) -> Generator[ModuleType]:
    monkeypatch.setattr(boto3, "client", lambda service, **_: clients[service])
    monkeypatch.setattr(docdb, "MongoClient", mongo)
    monkeypatch.setattr(docdb.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(
        docdb.urllib.request, "urlopen", lambda *_, **__: io.BytesIO(b"BEGIN CERTIFICATE")
    )
    monkeypatch.setattr(export, "OTLPMetricExporter", exporter)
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
        yield importlib.import_module(module_name)
    finally:
        sys.modules.pop(module_name, None)


class _Secrets:
    def get_secret_value(self, *, SecretId: str) -> dict[str, str]:  # noqa: N803 - AWS SDK spelling
        value = (
            {"username": "test", "password": "fake"}
            if SecretId == "docdb-test"
            else {"tenant_id": "123456", "token": "fake"}
        )
        return {"SecretString": json.dumps(value)}


@pytest.mark.parametrize(
    "stalled_lookup",
    [pytest.param(False, id="member-stalls"), pytest.param(True, id="lookup-stall")],
)
def test_slow_members_do_not_delay_healthy_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stalled_lookup: bool
) -> None:
    hanging = () if stalled_lookup else ("slow-one", "slow-two")
    healthy = ("healthy-one", "healthy-two")
    members = (*hanging, *healthy)
    blocked = Event()
    discovering_second = Event()
    started = {instance: Event() for instance in hanging}
    sent: list[tuple[float, MetricsData]] = []
    held_clients = {"192.0.2.10:5001", "192.0.2.10:5002"}
    waiting_on_retry = Event()
    retry_finished = Event()

    class DynamoDB(FakeDynamoDB):
        def batch_get_item(self, **kw: Any) -> dict[str, Any]:
            request = kw["RequestItems"]
            ((table, batch),) = request.items()
            keys = batch["Keys"]
            held = [key for key in keys if key["pk"]["S"].rsplit("#", 1)[1] in held_clients]
            if not stalled_lookup or not held:
                return super().batch_get_item(**kw)
            if held == keys:
                waiting_on_retry.set()
                try:
                    blocked.wait(timeout=3)
                    return super().batch_get_item(**kw)
                finally:
                    retry_finished.set()
            served = [key for key in keys if key not in held]
            response = super().batch_get_item(RequestItems={table: {"Keys": served}})
            response["UnprocessedKeys"] = {table: {"Keys": held}}
            return response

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

    class Mongo:
        def __init__(self, *, host: str, **_: Any) -> None:
            self.host = host
            self.admin = self

        def aggregate(self, _: Any) -> list[dict[str, Any]]:
            if self.host in started:
                started[self.host].set()
                blocked.wait(timeout=3)
                raise NetworkTimeout("simulated stall")
            connections: list[dict[str, Any]] = [{"client": "192.0.2.10:5000", "active": False}]
            if stalled_lookup and self.host == healthy[0]:
                connections.extend(
                    [
                        {"client": "192.0.2.10:5001", "active": False},
                        {
                            "client": "192.0.2.10:5002",
                            "active": True,
                            "effectiveUsers": [{"user": "direct"}],
                        },
                        {"client": "192.0.2.10:5003", "active": False},  # genuine miss
                    ]
                )
            return connections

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

    ddb = DynamoDB()
    clients = {
        "logs": FakeLogs([[auth_event(name, "192.0.2.10:5000", "test", 1) for name in healthy]]),
        "dynamodb": ddb,
        "rds": Rds(),
        "secretsmanager": _Secrets(),
    }
    with _load_handler(monkeypatch, tmp_path, clients, Mongo, Exporter) as handler:
        monkeypatch.setattr(handler, "_AUDIT_RESERVE_MS", 800)
        monkeypatch.setattr(handler, "_EXPORT_RESERVE_MS", 400, raising=False)
        monkeypatch.setattr(handler, "_EXPORT_TIMEOUT_S", 0.4 if stalled_lookup else 0.1)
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
            if stalled_lookup:
                with pytest.raises(RetryableError, match="incomplete attribution lookup"):
                    handler.lambda_handler({}, Context())
            else:
                with pytest.raises(
                    RuntimeError, match="could not list connections on slow-one, slow-two"
                ):
                    handler.lambda_handler({}, Context())
        finally:
            unblock()
            watchdog.cancel()
            watchdog.join()
            if waiting_on_retry.is_set():
                assert retry_finished.wait(timeout=3)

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
    expected = {(instance, "test"): 1 for instance in healthy}
    if stalled_lookup:
        assert waiting_on_retry.is_set()
        expected.update({(healthy[0], "direct"): 1, (healthy[0], "<unattributed>"): 1})
    assert points == expected
    assert "checkpoint" in ddb.items


def _run_after_audit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    remaining_ms: int,
    should_poll: bool,
    reserve_ms: int | None = None,
    export_timeout_s: float | None = None,
) -> None:
    class Context:
        aws_request_id = "test"
        function_name = "test"
        function_version = "test"
        memory_limit_in_mb = "128"
        remaining = 60_000

        def get_remaining_time_in_millis(self) -> int:
            return self.remaining

    context = Context()
    sent: list[MetricsData] = []
    discovered: list[bool] = []

    class DynamoDB(FakeDynamoDB):
        def put_item(self, **kw: Any) -> None:
            super().put_item(**kw)
            if kw["Item"]["pk"]["S"] == "checkpoint":
                context.remaining = remaining_ms

    class Rds:
        def describe_db_clusters(self, **_: Any) -> dict[str, Any]:
            discovered.append(True)
            return {"DBClusters": [{"DBClusterMembers": [{"DBInstanceIdentifier": "i1"}]}]}

        def describe_db_instances(self, **_: Any) -> dict[str, Any]:
            return {
                "DBInstances": [{"DBInstanceStatus": "available", "Endpoint": {"Address": "i1"}}]
            }

    class Mongo:
        def __init__(self, **_: Any) -> None:
            self.admin = self

        def aggregate(self, _: Any) -> list[dict[str, Any]]:
            return [{"client": "192.0.2.10:5000", "active": False}]

        def command(self, *_: Any) -> dict[str, Any]:
            return {"users": [{"user": "test", "roles": [{"role": "read", "db": "app"}]}]}

    class Exporter:
        def __init__(self, **_: Any) -> None:
            pass

        def export(self, data: MetricsData) -> MetricExportResult:
            sent.append(data)
            return MetricExportResult.SUCCESS

        def shutdown(self) -> None:
            pass

    ddb = DynamoDB()
    clients = {
        "logs": FakeLogs([[auth_event("i1", "192.0.2.10:5000", "test", 1)]]),
        "dynamodb": ddb,
        "rds": Rds(),
        "secretsmanager": _Secrets(),
    }
    with _load_handler(monkeypatch, tmp_path, clients, Mongo, Exporter) as handler:
        if reserve_ms is not None:
            monkeypatch.setattr(handler, "_EXPORT_RESERVE_MS", reserve_ms)
        if export_timeout_s is not None:
            monkeypatch.setattr(handler, "_EXPORT_TIMEOUT_S", export_timeout_s)
        if should_poll:
            summary = handler.lambda_handler({}, context)
            assert summary["connections"] == 1
            assert summary["audit_complete"]
        else:
            with pytest.raises(TimeoutError):
                handler.lambda_handler({}, context)

    assert ddb.items["checkpoint"]["next_start_ms"]
    assert ddb.items["conn#i1#192.0.2.10:5000"]["user"] == {"S": "test"}
    assert len(sent) == 1, "completed audit was not exported at the polling reserve"
    assert bool(discovered) is should_poll
    metrics = {
        metric.name: [point.value for point in metric.data.data_points]
        for resource in sent[0].resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if isinstance(metric.data, Gauge)
    }
    expected = {"docdb.attributor.audit_events": [1]}
    if should_poll:
        expected |= {"docdb.connections.open": [1], "docdb.user.role": [1]}
    assert metrics == expected


def test_stalled_audit_write_honours_audit_reserve_and_exports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started, release, finished = Event(), Event(), Event()
    sent: list[MetricsData] = []

    class DynamoDB(FakeDynamoDB):
        def put_item(self, **kw: Any) -> None:
            pk = kw["Item"]["pk"]["S"]
            if pk.endswith(":5001") and not started.is_set():
                started.set()
                try:
                    release.wait(timeout=2)
                    return  # Simulate the stalled write not landing before invocation exit.
                finally:
                    finished.set()
            super().put_item(**kw)

    class Rds:
        def describe_db_clusters(self, **_: Any) -> dict[str, Any]:
            return {"DBClusters": [{"DBClusterMembers": [{"DBInstanceIdentifier": "i1"}]}]}

        def describe_db_instances(self, **_: Any) -> dict[str, Any]:
            return {
                "DBInstances": [{"DBInstanceStatus": "available", "Endpoint": {"Address": "i1"}}]
            }

    class Mongo:
        def __init__(self, **_: Any) -> None:
            self.admin = self

        def aggregate(self, _: Any) -> list[dict[str, Any]]:
            return [
                {"client": "192.0.2.10:5000", "active": False},
                {"client": "192.0.2.10:5001", "active": False},
                {"client": "192.0.2.10:5002", "active": False},
            ]

        def command(self, *_: Any) -> dict[str, Any]:
            return {"users": [{"user": "u0", "roles": [{"role": "read", "db": "app"}]}]}

    class Exporter:
        def __init__(self, **_: Any) -> None:
            pass

        def export(self, data: MetricsData) -> MetricExportResult:
            sent.append(data)
            return MetricExportResult.SUCCESS

        def shutdown(self) -> None:
            pass

    ddb = DynamoDB()
    pages = [
        [
            auth_event("i1", "192.0.2.10:5000", "u0", 1),
            auth_event("i1", "192.0.2.10:5001", "u1", 2),
        ],
        [auth_event("i1", "192.0.2.10:5002", "u2", 3)],
    ]
    clients = {
        "logs": FakeLogs(pages),
        "dynamodb": ddb,
        "rds": Rds(),
        "secretsmanager": _Secrets(),
    }
    with _load_handler(monkeypatch, tmp_path, clients, Mongo, Exporter) as handler:
        deadline = monotonic() + 20.3

        class Context:
            aws_request_id = "test"
            function_name = "test"
            function_version = "test"
            memory_limit_in_mb = "128"

            def get_remaining_time_in_millis(self) -> int:
                return int((deadline - monotonic()) * 1_000)

        try:
            first = handler.lambda_handler({}, Context())
            assert not first["audit_complete"]
            assert started.is_set()
            assert not finished.is_set(), (
                "lambda_handler waited for a stalled audit write past the export reserve"
            )
            assert len(sent) == 1
            checkpoint = ddb.items["checkpoint"]
            assert "resume_start_ms" in checkpoint
            assert "resume_end_ms" in checkpoint
            assert "resume_token" not in checkpoint
        finally:
            release.set()
            if started.is_set():
                assert finished.wait(timeout=3)

        # Next invocation has plenty of time, resumes page 0, and attributes all three sockets.
        deadline = monotonic() + 60.0
        second = handler.lambda_handler({}, Context())
        assert second["audit_complete"]
        assert second["unattributed"] == 0
        assert second["connections"] == 3
        assert "resume_start_ms" not in ddb.items["checkpoint"]
        assert "resume_token" not in ddb.items["checkpoint"]

    points = {
        point.attributes["docdb.user"]: point.value
        for resource in sent[-1].resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "docdb.connections.open" and isinstance(metric.data, Gauge)
        for point in metric.data.data_points
        if point.attributes is not None
    }
    assert points == {"u0": 1, "u1": 1, "u2": 1}


@pytest.mark.parametrize(
    "remaining_ms, should_poll",
    [pytest.param(400, False, id="at-reserve"), pytest.param(5_000, True, id="enough-time")],
)
def test_export_after_audit_at_polling_reserve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, remaining_ms: int, should_poll: bool
) -> None:
    _run_after_audit(
        monkeypatch,
        tmp_path,
        remaining_ms=remaining_ms,
        should_poll=should_poll,
        reserve_ms=400,
        export_timeout_s=0.3,
    )


@pytest.mark.parametrize(
    ("remaining_ms", "should_poll"),
    [pytest.param(12_000, False, id="12s"), pytest.param(13_000, True, id="13s")],
)
def test_twelve_second_timeout_cannot_poll_without_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, remaining_ms: int, should_poll: bool
) -> None:
    _run_after_audit(monkeypatch, tmp_path, remaining_ms=remaining_ms, should_poll=should_poll)
