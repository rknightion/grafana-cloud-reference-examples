"""Scheduled entry point: read new audit events, snapshot open connections, export.

Everything expensive is built at module scope, once per execution environment. Reserved
concurrency is 1 because the audit checkpoint in DynamoDB has a single writer.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from time import monotonic
from typing import Any, cast

import boto3
from botocore.config import Config as BotoConfig
from pymongo import timeout
from pymongo.errors import PyMongoError

from grafana_cloud_common import ConfigError, configure, get_logger, sample_debug
from grafana_cloud_common.aws import CredentialProvider, LambdaContext

from .attribution import (
    ACTIVE,
    UNATTRIBUTED,
    SeriesKey,
    UserRole,
    attribute,
    group_connections,
    user_roles,
)
from .audit import LogsSender, ingest
from .config import Config
from .docdb import (
    ConnectionLister,
    RdsSender,
    SecretsSender,
    docdb_credentials,
    fetch_ca_bundle,
    poll_instances,
)
from .export import export_snapshot
from .store import AttributionStore, DynamoDBSender, IncompleteLookupError

configure()
_LOG = get_logger(__name__)
_EXPORT_TIMEOUT_S = 10.0
# Leave time for attribution, short role reads and the exporter after polling.
_EXPORT_RESERVE_MS = 12_000
# Leave time for polling, attribution, short role reads and the exporter after audit.
_AUDIT_RESERVE_MS = 20_000

CONFIG = Config.from_env()
# Standard retry mode backs off on FilterLogEvents throttling, whose quota is shared across
# the whole account and region.
_BOTO = BotoConfig(retries={"mode": "standard", "max_attempts": 5})
LOGS = cast(LogsSender, boto3.client("logs", config=_BOTO))
# Bound discovery calls too: a running SDK call cannot be cancelled by the polling pool.
RDS = cast(
    RdsSender,
    boto3.client(
        "rds",
        config=BotoConfig(
            connect_timeout=2, read_timeout=3, retries={"mode": "standard", "total_max_attempts": 2}
        ),
    ),
)
STORE = AttributionStore(
    cast(DynamoDBSender, boto3.client("dynamodb", config=_BOTO)),
    CONFIG.table_name,
    CONFIG.mapping_ttl_days,
)
GRAFANA = CredentialProvider(CONFIG.grafana_credentials_secret_id)
_USER, _PASSWORD = docdb_credentials(
    cast(SecretsSender, boto3.client("secretsmanager", config=_BOTO)),
    CONFIG.docdb_credentials_secret_id,
)
LISTER = ConnectionLister(_USER, _PASSWORD, fetch_ca_bundle(CONFIG.ca_bundle_url))


def _lookup(instance: str, users: dict[tuple[str, str], str]) -> Callable[[str], str | None]:
    def find(client: str) -> str | None:
        return users.get((instance, client))

    return find


def lambda_handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    sample_debug()
    ingested = ingest(
        LOGS,
        STORE,
        CONFIG.audit_log_group,
        backfill_minutes=CONFIG.audit_backfill_minutes,
        time_left_ms=context.get_remaining_time_in_millis,
        reserve_ms=_AUDIT_RESERVE_MS,
    )

    remaining_ms = context.get_remaining_time_in_millis()
    if remaining_ms <= 0:
        raise TimeoutError("audit finished with no time left to export")
    poll_failure: TimeoutError | None = None
    try:
        if remaining_ms <= _EXPORT_RESERVE_MS:
            raise TimeoutError("audit finished with no time left to poll DocumentDB members")
        deadline = monotonic() + (remaining_ms - _EXPORT_RESERVE_MS) / 1_000
        snapshots, failures = poll_instances(RDS, CONFIG.cluster_id, LISTER, deadline=deadline)
    except TimeoutError as exc:
        # Audit progress is already saved. Spend the remaining budget exporting its metric,
        # without reporting an empty connection snapshot as a successful poll.
        snapshots, failures = {}, {}
        poll_failure = exc
    failed = list(failures)
    for instance, cause in failures.items():
        _LOG.error("could not list connections", instance=instance, cause=cause)

    lookup_deadline = (
        monotonic() + context.get_remaining_time_in_millis() / 1_000 - _EXPORT_TIMEOUT_S
    )
    sockets = (
        (instance, str(c["client"]))
        for instance, (_, conns) in snapshots.items()
        for c in conns
        if c.get("client")
    )
    lookup_failure: IncompleteLookupError | None = None
    try:
        users = STORE.lookup(sockets, deadline=lookup_deadline)
    except IncompleteLookupError as exc:
        lookup_failure = exc
        users = exc.users
        _LOG.error("incomplete attribution lookup", unread_keys=len(exc.unread))

    counts: Counter[SeriesKey] = Counter()
    for instance, (_, conns) in snapshots.items():
        if lookup_failure is not None:
            # An unread key is not an unattributed connection. Keep authoritative live users.
            conns = [
                c
                for c in conns
                if (instance, str(c.get("client") or "")) not in lookup_failure.unread
                or attribute(c, None) != UNATTRIBUTED
            ]
        counts += group_connections(
            instance,
            conns,
            _lookup(instance, users),
            include_client_address=CONFIG.include_client_address,
        )

    roles: list[UserRole] = []
    for instance, (host, _) in snapshots.items():
        role_budget = context.get_remaining_time_in_millis() / 1_000 - _EXPORT_TIMEOUT_S
        if role_budget <= 0:
            break
        # Roles are cluster-wide and optional. Read them after attribution, with only the
        # time still available before the export reserve.
        try:
            with timeout(min(role_budget, 10.0)):
                found = LISTER.users(host)
        except PyMongoError as exc:
            _LOG.warning("could not read user roles", instance=instance, cause=str(exc))
            continue
        if found is None:
            _LOG.warning(
                "user roles skipped: the DocumentDB user lacks the viewUser action on admin"
            )
        else:
            roles = user_roles(found)
        break

    credential = GRAFANA.resolve()
    tenant = CONFIG.grafana_tenant_id or credential.tenant_id
    if not tenant:
        raise ConfigError(
            "no Grafana Cloud tenant id: put tenant_id in the credentials secret "
            "or set GRAFANA_CLOUD_TENANT_ID"
        )
    export_budget = min(_EXPORT_TIMEOUT_S, context.get_remaining_time_in_millis() / 1_000)
    if export_budget <= 0:
        raise TimeoutError("no time left to export DocumentDB metrics")
    export_snapshot(
        url=CONFIG.otlp_metrics_url,
        tenant_id=tenant,
        token=credential.token,
        cluster=CONFIG.cluster_id,
        counts=counts,
        roles=roles,
        audit_events=ingested.events,
        timeout_s=export_budget,
    )
    if poll_failure is not None:
        _LOG.warning(
            "exported audit metrics without a connection snapshot",
            audit_events=ingested.events,
            audit_complete=ingested.complete,
        )
        raise poll_failure

    summary = {
        "connections": sum(counts.values()),
        "active": sum(n for k, n in counts.items() if k.state == ACTIVE),
        "unattributed": sum(n for k, n in counts.items() if k.user == UNATTRIBUTED),
        "role_grants": len(roles),
        "series": len(counts),
        "audit_events": ingested.events,
        "audit_complete": ingested.complete,
        "failed_instances": failed,
    }
    _LOG.info("snapshot exported", **summary)
    if failed:
        # After exporting what we could: the error alarm should still fire.
        raise RuntimeError(f"could not list connections on {', '.join(failed)}")
    if lookup_failure is not None:
        raise lookup_failure
    return summary
