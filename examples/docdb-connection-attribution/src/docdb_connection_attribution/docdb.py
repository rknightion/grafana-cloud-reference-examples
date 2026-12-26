"""DocumentDB access: find the instances, then list each one's open connections."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from threading import Lock
from time import monotonic
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError
from pymongo import MongoClient, timeout
from pymongo.errors import OperationFailure, PyMongoError

from grafana_cloud_common import ConfigError

# $currentOp is refused (code 13, Authorization failure) unless the user has clusterMonitor AND
# read on admin; clusterMonitor alone can run only the currentOp command form.
CURRENT_OP_PIPELINE: list[dict[str, Any]] = [
    {"$currentOp": {"allUsers": True, "idleConnections": True}},
    {"$match": {"desc": "Conn"}},
    {
        "$project": {
            "_id": 0,
            "client": 1,
            "active": 1,
            "effectiveUsers": 1,
            "app": "$clientMetaData.application.name",
        }
    },
]


UNAUTHORIZED = 13
_POLL_WORKERS = 8
_InstanceSnapshot = tuple[str, list[dict[str, Any]]]


class RdsSender(Protocol):
    def describe_db_clusters(self, **kwargs: Any) -> Any: ...
    def describe_db_instances(self, **kwargs: Any) -> Any: ...


class SecretsSender(Protocol):
    def get_secret_value(self, **kwargs: Any) -> Any: ...


def poll_instances(
    rds: RdsSender, cluster_id: str, lister: ConnectionLister, *, deadline: float
) -> tuple[dict[str, _InstanceSnapshot], dict[str, str]]:
    """Return the snapshots received by the deadline and a reason for each failed member."""

    def remaining() -> float:
        return max(0.0, deadline - monotonic())

    def poll(instance: str) -> _InstanceSnapshot | None:
        if not remaining():
            raise TimeoutError("polling deadline exceeded")
        info = rds.describe_db_instances(DBInstanceIdentifier=instance)["DBInstances"][0]
        endpoint = info.get("Endpoint") or {}
        if info.get("DBInstanceStatus") != "available" or not endpoint.get("Address"):
            return None
        host = str(endpoint["Address"])
        # $currentOp only reports the instance it runs on. Use its own endpoint, not the
        # cluster endpoint, and share one time limit across the command and cursor reads.
        budget = remaining()
        if not budget:
            raise TimeoutError("polling deadline exceeded")
        try:
            with timeout(min(budget, 10.0)):
                connections = lister.open_connections(host)
        except PyMongoError:
            if remaining():
                lister.forget(host)
            raise
        if not remaining():
            raise TimeoutError("polling deadline exceeded")
        return host, connections

    if not remaining():
        raise TimeoutError("no time left to discover DocumentDB members")
    pool = ThreadPoolExecutor(max_workers=_POLL_WORKERS)
    try:
        discovery = pool.submit(rds.describe_db_clusters, DBClusterIdentifier=cluster_id)
        try:
            clusters = discovery.result(timeout=remaining())["DBClusters"]
        except TimeoutError as exc:
            raise TimeoutError("could not discover DocumentDB members before the deadline") from exc
        if not clusters:
            raise ConfigError(f"DocumentDB cluster {cluster_id!r} not found")
        jobs = {
            member["DBInstanceIdentifier"]: pool.submit(poll, member["DBInstanceIdentifier"])
            for member in clusters[0].get("DBClusterMembers", [])
        }
        done, _ = wait(jobs.values(), timeout=remaining())
        snapshots: dict[str, _InstanceSnapshot] = {}
        failures: dict[str, str] = {}
        for instance, job in jobs.items():
            if job not in done:
                failures[instance] = "polling deadline exceeded"
                continue
            try:
                snapshot = job.result()
            except (PyMongoError, BotoCoreError, ClientError, TimeoutError) as exc:
                failures[instance] = str(exc)
            else:
                if snapshot is not None:
                    snapshots[instance] = snapshot
        return snapshots, failures
    finally:
        # Do not let a running network call hold up export; the SDK timeouts bound its tail.
        pool.shutdown(wait=False, cancel_futures=True)


def docdb_credentials(secrets: SecretsSender, secret_id: str) -> tuple[str, str]:
    """(username, password) from a secret in the shape DocumentDB's own managed secrets use."""
    raw = secrets.get_secret_value(SecretId=secret_id)["SecretString"]
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            "DOCDB_CREDENTIALS_SECRET_ID must be JSON with username and password"
        ) from exc
    if not isinstance(doc, dict) or not doc.get("username") or not doc.get("password"):
        raise ConfigError("DOCDB_CREDENTIALS_SECRET_ID must be JSON with username and password")
    return str(doc["username"]), str(doc["password"])


def fetch_ca_bundle(url: str) -> str:
    """Download the RDS CA bundle once per execution environment and return its path."""
    path = os.path.join(tempfile.gettempdir(), "rds-ca-bundle.pem")
    if not os.path.exists(path):
        if not url.startswith("https://"):
            raise ConfigError("DOCDB_CA_BUNDLE_URL must be an https:// URL")
        with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - https enforced above
            body = resp.read()
        if b"BEGIN CERTIFICATE" not in body:
            raise ConfigError(f"{url} did not return a PEM certificate bundle")
        with open(path, "wb") as fh:
            fh.write(body)
    return path


class ConnectionLister:
    """Caches one MongoClient per instance across invocations.

    Reusing the client matters beyond latency: every fresh connection is itself an
    authenticate event, so reconnecting each minute would add audit volume for nothing.
    """

    __slots__ = ("_ca_path", "_clients", "_lock", "_password", "_username")

    def __init__(self, username: str, password: str, ca_path: str) -> None:
        self._username = username
        self._password = password
        self._ca_path = ca_path
        self._clients: dict[str, MongoClient[dict[str, Any]]] = {}
        self._lock = Lock()

    def _client(self, host: str) -> MongoClient[dict[str, Any]]:
        with self._lock:
            client = self._clients.get(host)
            if client is None:
                client = MongoClient(
                    host=host,
                    port=27017,
                    directConnection=True,
                    username=self._username,
                    password=self._password,
                    authSource="admin",
                    tls=True,
                    tlsCAFile=self._ca_path,
                    retryWrites=False,
                    appName="docdb-connection-attribution",
                    serverSelectionTimeoutMS=10_000,
                    connectTimeoutMS=5_000,
                    socketTimeoutMS=10_000,
                )
                self._clients[host] = client
            return client

    def open_connections(self, host: str) -> list[dict[str, Any]]:
        # A database-level aggregate; iterating the cursor follows getMore, so a cluster with
        # more connections than one batch (101 documents) is not silently truncated.
        return list(self._client(host).admin.aggregate(CURRENT_OP_PIPELINE))

    def users(self, host: str) -> list[dict[str, Any]] | None:
        """Every user and its granted roles, or None when this user may not view other users.

        Roles belong to the user, not the connection, so this is cluster-wide and read once a
        run. It needs the viewUser action on admin, which clusterMonitor does not grant; without
        it the connection counts still export and only the role series are missing.
        """
        try:
            return list(self._client(host).admin.command("usersInfo", 1).get("users", []))
        except OperationFailure as exc:
            if exc.code == UNAUTHORIZED:
                return None
            raise

    def forget(self, host: str) -> None:
        with self._lock:
            client = self._clients.pop(host, None)
        if client is not None:
            client.close()
