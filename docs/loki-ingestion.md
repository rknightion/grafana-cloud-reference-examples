---
kind: explanation
reader: contributor
---

# Pushing to Loki: labels, timestamps, batching

Read this before choosing labels, setting timestamps, or tuning batch sizes.

## Labels are the whole game

A Loki **stream** is one unique combination of label values. Every distinct
combination gets its own index entry, its own set of chunks, and its own write
path. Cardinality is therefore not a style question: it is the thing that decides
whether a query takes 200 ms or times out, and whether ingestion keeps up or
spends its life being rate-limited.

**A label derived from an object key is one stream per file.** A bucket receiving
10,000 files a day produces 10,000 streams a day, forever. That is an incident,
not a preference.

### What belongs in a label

Low-cardinality dimensions you would actually select on:

```logql
{service_name="acme-app-logs", bucket="acme-logs", env="prod"}
```

- `service_name` - what produced this
- `bucket` - where it came from
- `env`, `region`, `tenant` - deployment dimensions with a handful of values
- `prefix` - a *shallow* key prefix, one or two segments, where the layout is
  `<team>/<source>/<date>/...` and you stop before the date

### What does not

Anything whose value varies per record, per file, or per request. The client
**rejects** these rather than letting you find out from the bill:

`object_key`, `filename`, `path`, `key`, `request_id`, `trace_id`, `span_id`,
`user_id`, `customer_id`, `session_id`, `uuid`, `id`, `ip`, `timestamp`, `time`,
`date`, `message`, `line`

There is also a ceiling of 15 labels per stream. Loki's own server-side limit is
higher; a stream with 15 labels is almost always a mistake being made at scale.

## Structured metadata is where high-cardinality data goes

Loki 3 has **structured metadata**: per-line key/value pairs that are stored and
queryable but do **not** create a stream. It is the third element of an entry in
the push payload.

```json
{"streams":[{"stream":{"service_name":"x"},"values":[
  ["1757548800000000000","the log line",{"object_key":"logs/2026-09-11/a.gz","record":"41"}]
]}]}
```

Query it after the stream selector:

```logql
{service_name="acme-app-logs"} | object_key=~"logs/2026-09-.*" | record="41"
```

So the answer to "but I need to know which file a line came from" is always
structured metadata, never a label. Every example in this repo puts the object
key, the record number and the object version there.

Limits worth knowing: roughly 128 keys and 64 KB of structured metadata per line.
Entirely sufficient for provenance; not a place to put a copy of the record.

## Timestamps

Entries are epoch **nanoseconds**, as a string in the payload.

> In the Node library this is a `bigint`. A nanosecond epoch is 19 digits and a
> JS double carries about 16, so a `number` silently rounds the timestamp.
> Python's `int` is arbitrary-precision and has no such problem.

**Default to ingestion time.** Loki rejects a sample older than the tenant's
`reject_old_samples_max_age` - a week on Grafana Cloud unless you have had it
raised - with a **400**, which no amount of retrying fixes. A backfill of last
year's exports fails entirely, one batch at a time.

Extract timestamps from the records when you want event time and the data is
recent. `generic-s3` does this with `TIMESTAMP_FIELD` plus `TIMESTAMP_FORMAT`,
and `MAX_TIMESTAMP_AGE_SECONDS` falls back to ingestion time for anything older
rather than having the batch rejected.

For a genuine historical backfill, get the tenant limit raised first. There is no
client-side trick for it.

**Sort ascending within a stream.** Loki tolerates some out-of-order ingestion,
but an unsorted batch can be partially rejected with a 400. Both client libraries
sort for you.

## Batching

Two bounds, and both matter:

| Bound | Default | Why |
| --- | --- | --- |
| Lines per push | 5,000 | Amortises the round trip |
| Approximate bytes per push | 4 MiB | Keeps a 128 MB function inside memory, and inside the server's body limit |

5,000 tiny lines is a fine batch. 5,000 lines of a 200 KB JSON blob each is 1 GB.
An entry larger than the byte bound is still sent on its own rather than dropped:
losing a customer's log line because it is large is worse than one oversized
request, and Loki says clearly if it refuses.

## Rate limits, retries and duplicates

Grafana Cloud enforces a per-tenant ingest rate. A large fan-out - one Lambda per
object across a big S3 prefix - hits it, and every function then retries at once.

Three things handle this:

- **408, 425, 429, 500, 502, 503 and 504 are retried.** A 400 from a bad label
  set or an out-of-window timestamp is a permanent failure. For a 401 or 403 on
  the first attempt, the client retries with another token lookup if attempts remain.
- **`Retry-After` is honoured** in delta-seconds form, up to 30 seconds.
  HTTP-date values use local backoff instead.
- **Backoff uses full jitter.** Without jitter, a fan-out retries in lockstep and
  hits the same limit at the same instant.

Set `reserved_concurrency` before pointing an example at a bucket with a large
existing backlog. It is the only thing that actually bounds the fan-out.

### Diagnosing failed deliveries

For the Python S3 examples, match the `uri` in an `object failed` log to the
object in the SQS notification. The log also includes `message_id`, `error_type`,
`failure_class` and a short `reason`. Loki response bodies and parser diagnostics
are not included in these reasons.

For a `retryable` failure, redrive after the underlying problem clears. Investigate
an unexpected error before redriving. For a `permanent` failure, fix permissions
or configuration first, or upload corrected input instead of replaying a bad or
missing object. A queue-wide redrive retries every queued message and every object
in each notification, including objects that already shipped, so it can duplicate
lines. Redrive the whole queue only when all its messages are safe to retry.

The Node helper logs `error_type`, `failure_class` and `reason` for an object
failure, without the object URI or message ID. If you upgrade and filter Loki
retry warnings by the removed `detail` field, update your queries to use `status`.
The Python transport warning and generic-s3 timestamp warning use `error_type`
instead of `cause`. Node transport warnings no longer include `cause`; Node object
failure logs no longer include `uri` or `cause`, and malformed SQS logs no longer
include `message_id` or a JSON parser `cause`. Node Loki retry warnings no longer
include `retry_after_seconds`. Their messages are `loki push rejected` and
`loki push unauthorised`. Ignored EventBridge event logs no longer include
`detail_type`, and unrecognised event errors no longer list the event keys. Update
any queries or alerts that use these fields or messages.

### Delivery is at-least-once

Every Loki example can ship a line more than once. A retried push after a timeout
the server actually completed, an SQS redelivery, a DLQ redrive: each sends
lines Loki may already hold. That is the design, not a bug, and there is no
idempotency store behind it.

**Whether Loki can collapse the copy depends on the timestamp.** Loki treats two
entries as the same only when their labels, line content, structured metadata
and nanosecond timestamp all match. It rejects such a copy at ingest while the original is still in the
ingester's head block, and merges identical entries on read. Neither is a
guarantee: a copy that arrives after the original was flushed, or a query whose
partial responses are merged, can still show both.

- **Event time** (`TIMESTAMP_FIELD` in `generic-s3`, the line's own timestamp in
  `adobe-aem`): a redelivered line is identical, so Loki usually collapses it.
- **Ingestion time**, the `generic-s3` default and the fallback everywhere: a
  redelivered object is restamped, so both copies are always kept and a query
  counts them twice.

Prefer event time wherever the data carries one. `ReportBatchItemFailures` is
what keeps the blast radius to one message: without it a single bad object
redelivers the whole batch, and at ingestion time every line in it is doubled.

**Nothing here gives exactly-once.** An idempotency store, a DynamoDB table keyed
on the object's bucket, key and version with a conditional write (what Powertools'
Idempotency utility provides), stops a redelivered message being processed again.
It cannot commit atomically with the Loki push, so a function that dies after the
push and before recording completion still ships the object twice on retry. It
narrows the window; it does not close it. The examples do not ship one: it adds a
table, IAM and a per-object write to every deployment for a partial fix.

**SQS FIFO queues are not supported as the source.** S3 event notifications
cannot target a FIFO queue, so this only arises if you route through EventBridge
into one. The partial-failure handling reports each failed message on its own
and does not stop at the first failure within a message group, so a FIFO queue
would lose its ordering guarantee on a retry.

## Why JSON rather than protobuf

Loki's push API accepts protobuf + snappy, which is meaningfully more efficient at
high throughput. Both libraries here use JSON, because:

- The Python core is standard-library only and the Node core has no runtime
  dependencies, which keeps a minimal deployment package to a few tens of
  kilobytes with no third-party CVE surface.
- These examples are read as much as they are run, and a JSON body can be
  inspected with `curl` and `jq`.
- gzip on the request body recovers most of the wire-size difference.

Reach for protobuf when you are sustaining tens of MB/s to one tenant and have
measured the JSON path as the bottleneck. At that point you probably want Alloy
rather than a Lambda.

## Why not an off-the-shelf Python Loki library

There is no official Grafana Python SDK for Loki ingest; Grafana's own docs list
only third-party clients and state they cannot support them. Of the community
libraries, the maintained ones are `logging.Handler` integrations built around
Python `LogRecord` objects - designed for shipping an application's own log calls,
not arbitrary records read out of a file - and only one supports structured
metadata at all. None implement retry with backoff or honour `Retry-After`, all
pull in `requests` (about 2.6 MB installed), and the handler-with-background-thread
design fights a Lambda that freezes between invocations.

Hence roughly 250 lines of `urllib` here instead: fewer dependencies, the exact
retry semantics above, and structured metadata support.
