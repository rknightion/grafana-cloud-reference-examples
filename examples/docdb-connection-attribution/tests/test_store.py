from __future__ import annotations

import time
from threading import Barrier, Event
from types import SimpleNamespace
from typing import Any

import pytest
from docdb_connection_attribution import store as store_module
from docdb_connection_attribution.store import AttributionStore, mapping_key
from docdb_fakes import FakeDynamoDB

from grafana_cloud_common import RetryableError


def test_an_older_event_never_overwrites_a_newer_user(ddb: FakeDynamoDB) -> None:
    store = AttributionStore(ddb, "t", ttl_days=14)
    store.record("i1", "192.0.2.10:5000", "new", 20)
    store.record("i1", "192.0.2.10:5000", "new", 20)  # the overlap re-reads the same event
    store.record("i1", "192.0.2.10:5000", "old", 10)  # delivered late, out of order
    assert store.lookup([("i1", "192.0.2.10:5000")]) == {("i1", "192.0.2.10:5000"): "new"}


def test_lookup_batches_and_retries_unprocessed_keys() -> None:
    ddb = FakeDynamoDB(unprocessed_first=5)
    store = AttributionStore(ddb, "t", ttl_days=14)
    keys = [("i1", f"192.0.2.10:{p}") for p in range(250)]
    for i, c in keys:
        store.record(i, c, "u", 1)
    assert len(store.lookup(keys)) == 250
    assert ddb.batch_calls == 4  # three chunks of up to 100, plus one retry of held-back keys


def test_persistent_unprocessed_keys_are_not_a_successful_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)

    class ThrottledDynamoDB(FakeDynamoDB):
        def batch_get_item(self, **kw: Any) -> dict[str, Any]:
            self.batch_calls += 1
            # Eventually let an unbounded implementation exit instead of hanging the test.
            if self.batch_calls == 16:
                return {}
            return {"UnprocessedKeys": kw["RequestItems"]}

    ddb = ThrottledDynamoDB()
    store = AttributionStore(ddb, "t", ttl_days=14)
    with pytest.raises(RetryableError, match="incomplete attribution lookup"):
        store.lookup([("i1", "192.0.2.10:5000")])
    assert 1 < ddb.batch_calls < 16
    assert sleeps
    assert all(0 <= delay < 1 for delay in sleeps)


def test_a_hit_near_expiry_gets_its_ttl_extended(ddb: FakeDynamoDB) -> None:
    store = AttributionStore(ddb, "t", ttl_days=14)
    store.record("i1", "192.0.2.10:5000", "u", 1)
    store.record("i1", "192.0.2.10:6000", "u", 1)
    pk = mapping_key("i1", "192.0.2.10:5000")
    ddb.items[pk]["expires_at"] = {"N": str(int(time.time()) + 3600)}
    store.lookup([("i1", "192.0.2.10:5000"), ("i1", "192.0.2.10:6000")])
    assert ddb.updates == [pk]


def test_no_ttl_refresh_starts_at_lookup_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    deadline = 10.0
    now = 9.0
    monkeypatch.setattr(
        store_module, "time", SimpleNamespace(time=time.time, monotonic=lambda: now)
    )

    class Response(dict[str, Any]):
        def get(self, key: object, default: Any = None, /) -> Any:
            nonlocal now
            if key == "UnprocessedKeys":
                now = deadline  # The read finished; only the refresh phase is out of time.
            return super().get(key, default)

    class DynamoDB(FakeDynamoDB):
        def batch_get_item(self, **kw: Any) -> dict[str, Any]:
            return Response(super().batch_get_item(**kw))

    ddb = DynamoDB()
    store = AttributionStore(ddb, "t", ttl_days=14)
    key = ("i1", "192.0.2.10:5000")
    store.record(*key, "u", 1)
    ddb.items[mapping_key(*key)]["expires_at"] = {"N": "1"}

    assert store.lookup([key], deadline=deadline) == {key: "u"}
    assert not ddb.updates, "TTL refresh started after the lookup budget expired"


def test_lookup_does_not_wait_for_slow_ttl_refresh() -> None:
    started, release, finished = Event(), Event(), Event()

    class SlowDynamoDB(FakeDynamoDB):
        def update_item(self, **kw: Any) -> None:
            started.set()
            try:
                release.wait(timeout=3)  # Let the comparator finish even if it waits for cleanup.
                super().update_item(**kw)
            finally:
                finished.set()

    ddb = SlowDynamoDB()
    store = AttributionStore(ddb, "t", ttl_days=14)
    key = ("i1", "192.0.2.10:5000")
    store.record(*key, "u", 1)
    ddb.items[mapping_key(*key)]["expires_at"] = {"N": "1"}

    try:
        assert store.lookup([key], deadline=time.monotonic() + 0.5) == {key: "u"}
        assert started.is_set()
        assert not finished.is_set(), "lookup waited for a slow TTL refresh after its deadline"
    finally:
        release.set()
        if started.is_set():
            assert finished.wait(timeout=3)


def test_stale_hits_refresh_concurrently_without_recreating_a_deleted_item() -> None:
    deleted = mapping_key("i1", "192.0.2.10:5000")
    barrier = Barrier(2)

    class ExpiringDynamoDB(FakeDynamoDB):
        def update_item(self, **kw: Any) -> None:
            barrier.wait(timeout=2)
            if kw["Key"]["pk"]["S"] == deleted:
                del self.items[deleted]
            super().update_item(**kw)

    ddb = ExpiringDynamoDB()
    store = AttributionStore(ddb, "t", ttl_days=14)
    keys = [("i1", "192.0.2.10:5000"), ("i1", "192.0.2.10:6000")]
    for instance, client in keys:
        store.record(instance, client, "u", 1)
        ddb.items[mapping_key(instance, client)]["expires_at"] = {"N": "1"}

    assert store.lookup(keys) == dict.fromkeys(keys, "u")
    assert store.lookup(keys) == {keys[1]: "u"}
    assert ddb.updates == [mapping_key(*keys[1])]
