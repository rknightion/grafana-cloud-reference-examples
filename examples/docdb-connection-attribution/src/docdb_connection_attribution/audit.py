"""Read DocumentDB audit `authenticate` events into the attribution store.

Each authenticate event records the client socket (``remote_ip``, which includes the port) and
the user in ``param.user``; the top-level ``user`` field is empty on these events. The audit log
has one stream per instance, named after the instance identifier, so the stream name scopes the
socket to its instance.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

from grafana_cloud_common import get_logger

from .store import AttributionStore, Checkpoint

_LOG = get_logger(__name__)

AUTHENTICATE_PATTERN = '{ $.atype = "authenticate" }'
# CloudWatch Logs can deliver an event a minute or two after its timestamp. Each window starts
# this far before the previous one ended, and the store's condition makes the re-read harmless.
OVERLAP_MS = 5 * 60 * 1000


class LogsSender(Protocol):
    def filter_log_events(self, **kwargs: Any) -> Any: ...


@dataclass(frozen=True, slots=True)
class IngestResult:
    events: int
    mappings: int
    complete: bool


def parse_event(message: str) -> tuple[str, str, int] | None:
    """(remote_ip, user, ts_ms) for a successful authenticate event, else None."""
    try:
        m = json.loads(message)
    except json.JSONDecodeError:
        return None
    if not isinstance(m, dict) or m.get("atype") != "authenticate":
        return None
    param = m.get("param")
    if not isinstance(param, dict) or param.get("success") is not True:
        return None
    user, remote, ts = param.get("user"), m.get("remote_ip"), m.get("ts")
    if not user or not remote or not isinstance(ts, int):
        return None
    return str(remote), str(user), ts


def ingest(
    logs: LogsSender,
    store: AttributionStore,
    log_group: str,
    *,
    backfill_minutes: int,
    time_left_ms: Callable[[], int],
    reserve_ms: int = 20_000,
    now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
) -> IngestResult:
    """Read new authenticate events, stopping early to leave ``reserve_ms`` for the export.

    A run that stops early saves its window and page token, and the next run finishes the same
    window before starting a new one, so a first-run backfill or a slow page spreads over
    several runs instead of timing out.
    """
    checkpoint = store.load_checkpoint()
    if checkpoint.resume_start_ms is not None and checkpoint.resume_end_ms is not None:
        start, end, token = (
            checkpoint.resume_start_ms,
            checkpoint.resume_end_ms,
            checkpoint.resume_token,
        )
    else:
        end = now_ms()
        start = (
            checkpoint.next_start_ms
            if checkpoint.next_start_ms is not None
            else end - backfill_minutes * 60_000
        )
        token = None

    def budget_s() -> float:
        return max(0.0, (time_left_ms() - reserve_ms) / 1_000)

    latest: dict[tuple[str, str], tuple[int, str]] = {}
    events = 0
    saw_page = False
    complete = False
    logs_pool = ThreadPoolExecutor(max_workers=1)
    logs_timed_out = False
    try:
        while True:
            budget = budget_s()
            if budget <= 0:
                break
            kwargs: dict[str, Any] = {
                "logGroupName": log_group,
                "startTime": start,
                "endTime": end,
                "filterPattern": AUTHENTICATE_PATTERN,
            }
            if token:
                kwargs["nextToken"] = token
            try:
                page = logs_pool.submit(logs.filter_log_events, **kwargs).result(timeout=budget)
            except TimeoutError:
                logs_timed_out = True
                break
            saw_page = True
            pending: dict[tuple[str, str], tuple[int, str]] = {}
            for event in page.get("events", []):
                parsed = parse_event(event.get("message", ""))
                if parsed is None:
                    continue
                events += 1
                remote, user, ts = parsed
                key = (str(event.get("logStreamName", "")), remote)
                if key not in latest or ts > latest[key][0]:
                    latest[key] = pending[key] = (ts, user)
            # Only resume past this page once all of its mapping writes have finished.
            if not store.record_page(pending, remaining_s=budget_s):
                break
            token = page.get("nextToken")
            if not token:
                complete = True
                break
            if budget_s() <= 0:
                break
    finally:
        # A stalled FilterLogEvents call cannot be cancelled, so do not let it consume the reserve.
        logs_pool.shutdown(wait=not logs_timed_out, cancel_futures=True)

    if complete:
        store.save_checkpoint(Checkpoint(next_start_ms=max(start, end - OVERLAP_MS)))
    else:
        if saw_page or logs_timed_out:
            resume = Checkpoint(
                next_start_ms=checkpoint.next_start_ms,
                resume_start_ms=start,
                resume_end_ms=end,
                resume_token=token,
            )
            if resume != checkpoint:
                store.save_checkpoint(resume)
        _LOG.warning("audit read incomplete, resuming next run", window_start_ms=start)
    return IngestResult(events=events, mappings=len(latest), complete=complete)
