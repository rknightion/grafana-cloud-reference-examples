"""DynamoDB state: which user authenticated on each (instance, ip:port), plus the audit checkpoint.

One item per client socket, keyed ``conn#<instance>#<ip:port>``, and one checkpoint item. The
mapping has to outlive a single run because a leaked connection can stay open for days after
the only audit event that names its user.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any, Protocol

from botocore.exceptions import ClientError

from grafana_cloud_common import RetryableError

CHECKPOINT_KEY = "checkpoint"
_BATCH_GET_LIMIT = 100
_BATCH_GET_RETRIES = 4
_WRITE_WORKERS = 8
_THROTTLE_CODES = frozenset(
    {"ProvisionedThroughputExceededException", "RequestLimitExceeded", "ThrottlingException"}
)


class DynamoDBSender(Protocol):
    def get_item(self, **kwargs: Any) -> Any: ...
    def put_item(self, **kwargs: Any) -> Any: ...
    def update_item(self, **kwargs: Any) -> Any: ...
    def batch_get_item(self, **kwargs: Any) -> Any: ...


def mapping_key(instance: str, client: str) -> str:
    return f"conn#{instance}#{client}"


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """Where the next audit read starts.

    ``resume_*`` is set only when a run ran out of time mid-window: the next run continues that
    exact window from its saved page token (or page 0 when ``resume_token`` is None) rather than
    starting a new one and skipping the rest.
    """

    next_start_ms: int | None = None
    resume_start_ms: int | None = None
    resume_end_ms: int | None = None
    resume_token: str | None = None


class IncompleteLookupError(RetryableError):
    """The read could not finish; keep confirmed hits separate from unread keys."""

    def __init__(self, users: dict[tuple[str, str], str], unread: set[tuple[str, str]]) -> None:
        super().__init__(f"incomplete attribution lookup: {len(unread)} unread keys")
        self.users = users
        self.unread = unread


class AttributionStore:
    __slots__ = ("_client", "_table", "_ttl_seconds")

    def __init__(self, client: DynamoDBSender, table: str, ttl_days: int) -> None:
        self._client = client
        self._table = table
        self._ttl_seconds = ttl_days * 86400

    def load_checkpoint(self) -> Checkpoint:
        item = self._client.get_item(
            TableName=self._table, Key={"pk": {"S": CHECKPOINT_KEY}}, ConsistentRead=True
        ).get("Item")
        if not item:
            return Checkpoint()

        def num(name: str) -> int | None:
            return int(item[name]["N"]) if name in item else None

        token = item.get("resume_token", {}).get("S")
        return Checkpoint(num("next_start_ms"), num("resume_start_ms"), num("resume_end_ms"), token)

    def save_checkpoint(self, checkpoint: Checkpoint) -> None:
        item: dict[str, Any] = {"pk": {"S": CHECKPOINT_KEY}}
        for name in ("next_start_ms", "resume_start_ms", "resume_end_ms"):
            value = getattr(checkpoint, name)
            if value is not None:
                item[name] = {"N": str(value)}
        if checkpoint.resume_token:
            item["resume_token"] = {"S": checkpoint.resume_token}
        self._client.put_item(TableName=self._table, Item=item)

    def record(self, instance: str, client: str, user: str, ts_ms: int) -> None:
        """Store who authenticated on this socket, unless a newer event is already stored.

        The audit window overlaps between runs on purpose, so the same event arrives more than
        once; the condition makes that idempotent and keeps out-of-order delivery from
        overwriting a newer user with an older one.
        """
        expires_at = int(time.time()) + self._ttl_seconds
        try:
            self._client.put_item(
                TableName=self._table,
                Item={
                    "pk": {"S": mapping_key(instance, client)},
                    "user": {"S": user},
                    "ts": {"N": str(ts_ms)},
                    "expires_at": {"N": str(expires_at)},
                },
                ConditionExpression="attribute_not_exists(pk) OR ts < :ts",
                ExpressionAttributeValues={":ts": {"N": str(ts_ms)}},
            )
        except Exception as exc:  # botocore's modelled exceptions are per-client classes
            if _error_code(exc) != "ConditionalCheckFailedException":
                raise

    def _filter_unwritten(
        self,
        pool: ThreadPoolExecutor,
        chunk: list[tuple[tuple[str, str], tuple[int, str]]],
        remaining_s: Callable[[], float] | None,
    ) -> list[tuple[tuple[str, str], tuple[int, str]]] | None:
        """Return entries not yet stored with an equal or newer timestamp, or None on timeout."""
        by_pk: dict[str, tuple[int, tuple[tuple[str, str], tuple[int, str]]]] = {}
        for entry in chunk:
            (instance, client), (ts_ms, _) = entry
            by_pk[mapping_key(instance, client)] = (ts_ms, entry)
        request = {
            self._table: {
                "Keys": [{"pk": {"S": pk}} for pk in by_pk],
                "ConsistentRead": True,
            }
        }
        try:
            if remaining_s is not None:
                budget = remaining_s()
                if budget <= 0:
                    return None
                resp = pool.submit(self._client.batch_get_item, RequestItems=request).result(
                    timeout=budget
                )
            else:
                resp = self._client.batch_get_item(RequestItems=request)
        except TimeoutError:
            if remaining_s is None:
                raise
            return None
        except ClientError as exc:
            if _error_code(exc) not in _THROTTLE_CODES:
                raise
            # Throttled pre-check: fall back to conditional writes rather than skipping anything.
            return chunk

        already_current: set[str] = set()
        for item in resp.get("Responses", {}).get(self._table, []):
            pk = item.get("pk", {}).get("S")
            raw_ts = item.get("ts", {}).get("N")
            if (
                pk is not None
                and pk in by_pk
                and raw_ts is not None
                and int(raw_ts) >= by_pk[pk][0]
            ):
                already_current.add(pk)
        return [entry for pk, (_, entry) in by_pk.items() if pk not in already_current]

    def record_page(
        self,
        mappings: Mapping[tuple[str, str], tuple[int, str]],
        *,
        remaining_s: Callable[[], float] | None = None,
    ) -> bool:
        """Persist distinct socket mappings before the budget expires.

        Returns True once every mapping on the page is stored (including any already present
        with an equal or newer timestamp), or False if the time budget expired first so the
        caller can keep the page token and resume without losing or repeating written entries.
        """
        if not mappings:
            return True
        if remaining_s is not None and remaining_s() <= 0:
            return False

        def write(entry: tuple[tuple[str, str], tuple[int, str]]) -> bool:
            if remaining_s is not None and remaining_s() <= 0:
                return False
            (instance, client), (ts_ms, user) = entry
            self.record(instance, client, user, ts_ms)
            return True

        items = list(mappings.items())
        pool = ThreadPoolExecutor(max_workers=_WRITE_WORKERS)
        complete = False
        try:
            for offset in range(0, len(items), _BATCH_GET_LIMIT):
                chunk = items[offset : offset + _BATCH_GET_LIMIT]
                to_write = self._filter_unwritten(pool, chunk, remaining_s)
                if to_write is None:
                    return False
                if not to_write:
                    continue
                entries = iter(to_write)
                next_entry: tuple[tuple[str, str], tuple[int, str]] | None = None
                jobs: set[Future[bool]] = set()
                while True:
                    while len(jobs) < _WRITE_WORKERS:
                        if next_entry is None:
                            next_entry = next(entries, None)
                        if next_entry is None:
                            break
                        if remaining_s is not None and remaining_s() <= 0:
                            return False
                        jobs.add(pool.submit(write, next_entry))
                        next_entry = None
                    if not jobs:
                        break
                    budget = None if remaining_s is None else max(0.0, remaining_s())
                    done, jobs = wait(jobs, timeout=budget, return_when=FIRST_COMPLETED)
                    if not done:
                        return False
                    incomplete = False
                    for job in done:
                        if not job.result():
                            incomplete = True
                    if incomplete:
                        return False
            complete = True
            return True
        finally:
            # An unfinished write must not consume the export reserve; the next run skips
            # whatever succeeded and retries the rest.
            pool.shutdown(wait=complete or remaining_s is None, cancel_futures=True)

    def lookup(
        self, keys: Iterable[tuple[str, str]], *, deadline: float | None = None
    ) -> dict[tuple[str, str], str]:
        """Users for these sockets. An incomplete read raises with the hits and unread keys.

        The optional monotonic deadline bounds reads and stale-hit refreshes so export can
        still run. An unfinished refresh does not discard a completed read.
        """
        wanted = {mapping_key(i, c): (i, c) for i, c in keys}
        found: dict[tuple[str, str], str] = {}
        stale: list[str] = []
        refresh_before = int(time.time()) + self._ttl_seconds // 2
        pending = list(wanted)
        pool = ThreadPoolExecutor(max_workers=1) if pending and deadline is not None else None

        def incomplete(request: Mapping[str, Any]) -> IncompleteLookupError:
            unread = {wanted[k] for k in pending}
            unread.update(wanted[key["pk"]["S"]] for key in request[self._table]["Keys"])
            return IncompleteLookupError(found, unread.difference(found))

        try:
            while pending:
                chunk, pending = pending[:_BATCH_GET_LIMIT], pending[_BATCH_GET_LIMIT:]
                request: Mapping[str, Any] = {
                    self._table: {"Keys": [{"pk": {"S": k}} for k in chunk]}
                }
                retries = 0
                while request:
                    try:
                        if pool is not None and deadline is not None:
                            if time.monotonic() >= deadline:
                                raise incomplete(request)
                            read = pool.submit(self._client.batch_get_item, RequestItems=request)
                            resp = read.result(timeout=max(0.0, deadline - time.monotonic()))
                        else:
                            resp = self._client.batch_get_item(RequestItems=request)
                    except TimeoutError as exc:
                        if pool is None:
                            raise
                        raise incomplete(request) from exc
                    except ClientError as exc:
                        if _error_code(exc) not in _THROTTLE_CODES:
                            raise
                        raise incomplete(request) from exc
                    for item in resp.get("Responses", {}).get(self._table, []):
                        pk = item["pk"]["S"]
                        found[wanted[pk]] = item["user"]["S"]
                        if int(item.get("expires_at", {}).get("N", "0")) < refresh_before:
                            stale.append(pk)
                    request = resp.get("UnprocessedKeys") or {}
                    if request:
                        if retries >= _BATCH_GET_RETRIES:
                            raise incomplete(request)
                        delay = random.uniform(0.0, 0.05 * 2**retries)  # noqa: S311 - retry jitter
                        if deadline is not None and time.monotonic() + delay >= deadline:
                            raise incomplete(request)
                        time.sleep(delay)
                        retries += 1
        finally:
            if pool is not None:
                # A running SDK read cannot be cancelled, but it must not delay export.
                pool.shutdown(wait=False, cancel_futures=True)
        if stale:
            self._refresh_stale(stale, deadline)
        return found

    def _refresh_stale(self, stale: list[str], deadline: float | None) -> None:
        expires_at = str(int(time.time()) + self._ttl_seconds)
        keys = iter(stale)

        def refresh(pk: str) -> None:
            if deadline is None or time.monotonic() < deadline:
                self._refresh(pk, expires_at)

        pool = ThreadPoolExecutor(max_workers=_WRITE_WORKERS)
        jobs = set()
        try:
            while True:
                while len(jobs) < _WRITE_WORKERS:
                    if deadline is not None and time.monotonic() >= deadline:
                        break
                    pk = next(keys, None)
                    if pk is None:
                        break
                    jobs.add(pool.submit(refresh, pk))
                if not jobs:
                    break
                budget = None if deadline is None else max(0.0, deadline - time.monotonic())
                done, jobs = wait(jobs, timeout=budget, return_when=FIRST_COMPLETED)
                if not done:
                    break
                for job in done:
                    job.result()
        finally:
            # Refreshes maintain future attribution; an in-flight write must not block this one.
            pool.shutdown(wait=deadline is None, cancel_futures=True)

    def _refresh(self, pk: str, expires_at: str) -> None:
        try:
            self._client.update_item(
                TableName=self._table,
                Key={"pk": {"S": pk}},
                UpdateExpression="SET expires_at = :e",
                # A TTL deletion between the read and refresh must not recreate a userless row.
                ConditionExpression="attribute_exists(pk)",
                ExpressionAttributeValues={":e": {"N": expires_at}},
            )
        except Exception as exc:
            if _error_code(exc) != "ConditionalCheckFailedException":
                raise


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", ""))
    return ""
