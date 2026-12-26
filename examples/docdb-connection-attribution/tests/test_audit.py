from __future__ import annotations

import json
from threading import Event, Lock
from time import monotonic
from typing import Any

from docdb_connection_attribution.audit import OVERLAP_MS, ingest, parse_event
from docdb_connection_attribution.store import AttributionStore, Checkpoint
from docdb_fakes import FakeDynamoDB, FakeLogs, auth_event

NOW = 1_800_000_000_000


def _store(ddb: FakeDynamoDB) -> AttributionStore:
    return AttributionStore(ddb, "t", ttl_days=14)


def test_parse_event_keeps_successful_authentications_only() -> None:
    ok = json.loads(auth_event("i1", "192.0.2.10:5000", "app", 1)["message"])
    assert parse_event(json.dumps(ok)) == ("192.0.2.10:5000", "app", 1)
    failed = json.loads(auth_event("i1", "192.0.2.10:5000", "app", 1, success=False)["message"])
    assert parse_event(json.dumps(failed)) is None
    assert parse_event(json.dumps({"atype": "authCheck", "ts": 1})) is None
    assert parse_event("not json") is None


def test_latest_event_wins_per_instance_and_socket(ddb: FakeDynamoDB) -> None:
    logs = FakeLogs(
        [
            [
                # Out of order on purpose: FilterLogEvents does not promise time order.
                auth_event("i1", "192.0.2.10:5000", "new", 2),
                auth_event("i1", "192.0.2.10:5000", "old", 1),
                auth_event("i2", "192.0.2.10:5000", "other-instance", 3),
            ]
        ]
    )
    store = _store(ddb)
    ingest(logs, store, "g", backfill_minutes=60, time_left_ms=lambda: 60_000, now_ms=lambda: NOW)
    found = store.lookup([("i1", "192.0.2.10:5000"), ("i2", "192.0.2.10:5000")])
    assert found == {("i1", "192.0.2.10:5000"): "new", ("i2", "192.0.2.10:5000"): "other-instance"}


def test_first_run_backfills_then_overlaps_the_next_window(ddb: FakeDynamoDB) -> None:
    logs = FakeLogs([[]])
    store = _store(ddb)
    ingest(logs, store, "g", backfill_minutes=60, time_left_ms=lambda: 60_000, now_ms=lambda: NOW)
    assert logs.calls[0]["startTime"] == NOW - 60 * 60_000
    assert store.load_checkpoint().next_start_ms == NOW - OVERLAP_MS


def test_an_interrupted_read_resumes_the_same_window(ddb: FakeDynamoDB) -> None:
    pages = [[auth_event("i1", f"192.0.2.10:{p}", f"u{p}", p)] for p in range(3)]
    store = _store(ddb)

    first = ingest(
        FakeLogs(pages),
        store,
        "g",
        backfill_minutes=60,
        # Enough budget for page 0, then below the reserve before page 1.
        time_left_ms=lambda: 1_000 if ddb.items else 60_000,
        now_ms=lambda: NOW,
    )
    assert not first.complete
    saved = store.load_checkpoint()
    assert saved.resume_token == "1"

    logs = FakeLogs(pages)
    second = ingest(
        logs,
        store,
        "g",
        backfill_minutes=60,
        time_left_ms=lambda: 60_000,
        now_ms=lambda: NOW + 60_000,
    )
    assert second.complete
    assert logs.calls[0]["nextToken"] == "1"
    assert logs.calls[0]["startTime"] == saved.resume_start_ms
    assert logs.calls[0]["endTime"] == saved.resume_end_ms
    assert store.lookup([("i1", "192.0.2.10:2")]) == {("i1", "192.0.2.10:2"): "u2"}
    assert store.load_checkpoint().resume_token is None


def test_slow_audit_writes_leave_time_to_resume_without_losing_mappings() -> None:
    class SlowDynamoDB(FakeDynamoDB):
        remaining_ms = 60_000
        lock = Lock()

        def put_item(self, **kw: Any) -> None:
            with self.lock:
                # Charge elapsed time at the network boundary without a wall-clock sleep.
                self.remaining_ms -= 12_000 if "ConditionExpression" in kw else 1_000
                super().put_item(**kw)

    ddb = SlowDynamoDB()
    store = _store(ddb)
    first_page = {("i1", f"192.0.2.10:{port}"): f"u{port}" for port in range(5000, 5004)}
    last_key = ("i1", "192.0.2.10:6000")
    pages = [
        [auth_event(*key, user, 2) for key, user in first_page.items()],
        [auth_event("i1", "192.0.2.10:5000", "older", 1), auth_event(*last_key, "last", 3)],
    ]
    logs = FakeLogs(pages)

    def run() -> bool:
        return ingest(
            logs,
            store,
            "g",
            backfill_minutes=60,
            time_left_ms=lambda: ddb.remaining_ms,
            reserve_ms=20_000,
            now_ms=lambda: NOW,
        ).complete

    assert not run(), "audit ran past the reserve instead of saving a resume token"
    assert 0 < ddb.remaining_ms < 20_000
    assert store.load_checkpoint().resume_token == "1"
    assert store.lookup([*first_page, last_key]) == first_page

    ddb.remaining_ms = 60_000
    assert run()
    assert store.load_checkpoint().resume_token is None
    assert store.lookup([*first_page, last_key]) == first_page | {last_key: "last"}


def test_large_page_honours_audit_reserve_and_resumes_without_repeating() -> None:
    class SlowDynamoDB(FakeDynamoDB):
        remaining_ms = 60_000
        mapping_puts = 0
        lock = Lock()

        def put_item(self, **kw: Any) -> None:
            with self.lock:
                if "ConditionExpression" in kw:
                    self.mapping_puts += 1
                    self.remaining_ms -= 500
                else:
                    self.remaining_ms -= 100
                super().put_item(**kw)

    ddb = SlowDynamoDB()
    store = _store(ddb)
    # 130 distinct sockets on one page: 130 * 500 ms = 65s exceeds the full 60s budget if unbounded.
    first_page = {("i1", f"192.0.2.10:{port}"): f"u{port}" for port in range(5000, 5130)}
    last_key = ("i1", "192.0.2.10:6000")
    pages = [
        [auth_event(*key, user, 2) for key, user in first_page.items()],
        [auth_event(*last_key, "last", 3)],
    ]
    logs = FakeLogs(pages)

    def run() -> bool:
        return ingest(
            logs,
            store,
            "g",
            backfill_minutes=60,
            time_left_ms=lambda: ddb.remaining_ms,
            reserve_ms=20_000,
            now_ms=lambda: NOW,
        ).complete

    assert not run(), "audit exhausted the page instead of stopping at the reserve"
    assert ddb.remaining_ms >= 12_000, (
        f"page writes consumed the export reserve ({ddb.remaining_ms} ms left)"
    )
    saved = store.load_checkpoint()
    assert saved.resume_start_ms is not None and saved.resume_end_ms is not None
    assert saved.resume_token is None, (
        "advanced past page 0 before all of its mappings were written"
    )
    written_in_run_1 = store.lookup(first_page)
    assert 0 < len(written_in_run_1) < len(first_page)

    # Resuming repeats page 0, skips already-written mappings, and finishes both pages in one run.
    ddb.remaining_ms = 60_000
    assert run(), "resumed run did not finish the interrupted page and remaining window"
    assert ddb.remaining_ms >= 12_000
    finished = store.load_checkpoint()
    assert finished.resume_start_ms is None
    assert finished.resume_end_ms is None
    assert finished.resume_token is None
    assert store.lookup([*first_page, last_key]) == first_page | {last_key: "last"}
    assert ddb.mapping_puts < len(first_page) + 10, (
        f"resumed run repeated already-written mappings ({ddb.mapping_puts} puts)"
    )


def test_stalled_filter_log_events_honours_audit_reserve(ddb: FakeDynamoDB) -> None:
    started, release, finished = Event(), Event(), Event()

    class StallingLogs(FakeLogs):
        def filter_log_events(self, **kw: Any) -> dict[str, Any]:
            if kw.get("nextToken") == "1":
                started.set()
                try:
                    release.wait(timeout=2)
                    return super().filter_log_events(**kw)
                finally:
                    finished.set()
            return super().filter_log_events(**kw)

    pages = [
        [auth_event("i1", "192.0.2.10:5000", "u0", 1)],
        [auth_event("i1", "192.0.2.10:5001", "u1", 2)],
    ]
    store = _store(ddb)
    deadline = monotonic() + 20.3

    try:
        result = ingest(
            StallingLogs(pages),
            store,
            "g",
            backfill_minutes=60,
            time_left_ms=lambda: int((deadline - monotonic()) * 1_000),
            reserve_ms=20_000,
            now_ms=lambda: NOW,
        )
        assert not result.complete
        assert started.is_set()
        assert not finished.is_set(), (
            "audit waited for a stalled FilterLogEvents call past the reserve"
        )
        assert store.load_checkpoint().resume_token == "1"
        assert store.lookup([("i1", "192.0.2.10:5000")]) == {("i1", "192.0.2.10:5000"): "u0"}
    finally:
        release.set()
        if started.is_set():
            assert finished.wait(timeout=3)


def test_ingest_skips_page_read_when_already_at_audit_reserve(ddb: FakeDynamoDB) -> None:
    logs = FakeLogs([[auth_event("i1", "192.0.2.10:5000", "u0", 1)]])
    store = _store(ddb)
    result = ingest(
        logs,
        store,
        "g",
        backfill_minutes=60,
        time_left_ms=lambda: 15_000,
        reserve_ms=20_000,
        now_ms=lambda: NOW,
    )
    assert not result.complete
    assert result.events == 0
    assert not logs.calls, "audit started reading a page with no budget above reserve"
    assert store.load_checkpoint() == Checkpoint()


def test_first_page_timeout_preserves_initial_window_for_retry(ddb: FakeDynamoDB) -> None:
    started, release, finished = Event(), Event(), Event()

    class StallingLogs(FakeLogs):
        def filter_log_events(self, **kw: Any) -> dict[str, Any]:
            started.set()
            try:
                release.wait(timeout=2)
                return super().filter_log_events(**kw)
            finally:
                finished.set()

    store = _store(ddb)
    expected_start = NOW - 60 * 60_000
    try:
        first = ingest(
            StallingLogs([[]]),
            store,
            "g",
            backfill_minutes=60,
            time_left_ms=lambda: 20_050,
            reserve_ms=20_000,
            now_ms=lambda: NOW,
        )
        assert not first.complete
        assert first.events == 0
        assert started.is_set()
        assert not finished.is_set()
        assert store.load_checkpoint() == Checkpoint(
            resume_start_ms=expected_start,
            resume_end_ms=NOW,
            resume_token=None,
        )
    finally:
        release.set()
        if started.is_set():
            assert finished.wait(timeout=3)

    retry_logs = FakeLogs([[auth_event("i1", "192.0.2.10:5000", "u0", expected_start + 1)]])
    second = ingest(
        retry_logs,
        store,
        "g",
        backfill_minutes=60,
        time_left_ms=lambda: 60_000,
        reserve_ms=20_000,
        now_ms=lambda: NOW + 60_000,
    )
    assert second.complete
    assert retry_logs.calls[0]["startTime"] == expected_start
    assert retry_logs.calls[0]["endTime"] == NOW
    assert "nextToken" not in retry_logs.calls[0]
    assert store.lookup([("i1", "192.0.2.10:5000")]) == {("i1", "192.0.2.10:5000"): "u0"}
    assert store.load_checkpoint() == Checkpoint(next_start_ms=NOW - OVERLAP_MS)
