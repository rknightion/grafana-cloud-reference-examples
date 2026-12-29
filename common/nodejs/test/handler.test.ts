import { describe, expect, it, vi } from 'vitest';

import { ConfigError, ParseError, PermanentError, RetryableError } from '../src/errors.js';
import { parseEvent, processMessages, toResponse } from '../src/aws/handler.js';
import type { S3ObjectRef } from '../src/aws/s3.js';

function s3Record(key: string, bucket = 'acme-logs', size = 42): Record<string, unknown> {
  return {
    eventSource: 'aws:s3',
    eventName: 'ObjectCreated:Put',
    s3: { bucket: { name: bucket }, object: { key, size } },
  };
}

function removalRecord(key: string): Record<string, unknown> {
  return { ...s3Record(key), eventName: 'ObjectRemoved:Delete' };
}

function sqsRecord(messageId: string, body: unknown): Record<string, unknown> {
  return {
    eventSource: 'aws:sqs',
    messageId,
    body: typeof body === 'string' ? body : JSON.stringify(body),
  };
}

function eventBridgeCreated(key: string, bucket = 'acme-logs', size = 9): Record<string, unknown> {
  return {
    'detail-type': 'Object Created',
    detail: { bucket: { name: bucket }, object: { key, size } },
  };
}

function captureStdout(): { lines: string[]; restore: () => void } {
  const lines: string[] = [];
  const spy = vi.spyOn(process.stdout, 'write').mockImplementation((chunk: string | Uint8Array) => {
    lines.push(typeof chunk === 'string' ? chunk : Buffer.from(chunk).toString('utf8'));
    return true;
  });
  return { lines, restore: () => spy.mockRestore() };
}

describe('parseEvent', () => {
  it('handles a direct S3 notification', () => {
    const messages = parseEvent({ Records: [s3Record('logs/app.log')] });
    expect(messages).toHaveLength(1);
    expect(messages[0]?.messageId).toBeUndefined();
    expect(messages[0]?.objects[0]).toEqual({
      bucket: 'acme-logs',
      key: 'logs/app.log',
      sizeBytes: 42,
    });
  });

  it('URL-decodes the object key', () => {
    // S3 encodes the key and uses '+' for spaces. Skipping this produces a
    // NoSuchKey that reads like a permissions problem.
    const messages = parseEvent({ Records: [s3Record('logs/my+file+%231.log.gz')] });
    expect(messages[0]?.objects[0]?.key).toBe('logs/my file #1.log.gz');
  });

  it('keeps the message id for an SQS-wrapped notification', () => {
    const messages = parseEvent({
      Records: [sqsRecord('m-1', { Records: [s3Record('a.log')] })],
    });
    expect(messages[0]?.messageId).toBe('m-1');
    expect(messages[0]?.objects[0]?.key).toBe('a.log');
  });

  it('ignores the S3 test event', () => {
    // S3 sends this once when a notification config is created. A handler that
    // assumes Records exists crashes on the first event after deploy.
    const body = { Service: 'Amazon S3', Event: 's3:TestEvent', Bucket: 'acme-logs' };
    expect(parseEvent({ Records: [sqsRecord('m-1', body)] })).toEqual([]);
  });

  it('ignores a direct S3 setup test event', () => {
    const event = { Service: 'Amazon S3', Event: 's3:TestEvent', Bucket: 'acme-logs' };
    expect(parseEvent(event)).toEqual([]);
  });

  it.each([
    { label: 'missing event', event: { Service: 'Amazon S3' } },
    { label: 'wrong service', event: { Service: 'Other', Event: 's3:TestEvent' } },
    { label: 'wrong event', event: { Service: 'Amazon S3', Event: 'ObjectCreated:Put' } },
    {
      label: 'invalid records',
      event: { Service: 'Amazon S3', Event: 's3:TestEvent', Records: null },
    },
  ])('rejects malformed direct setup event ($label)', ({ event }) => {
    expect(() => parseEvent(event)).toThrow(PermanentError);
  });

  it('does not let setup fields hide direct S3 object records', () => {
    const event = {
      Service: 'Amazon S3',
      Event: 's3:TestEvent',
      Records: [s3Record('good.log')],
    };
    const messages = parseEvent(event);
    expect(messages).toHaveLength(1);
    expect(messages[0]?.messageId).toBeUndefined();
    expect(messages[0]?.objects[0]?.key).toBe('good.log');
  });

  it('reports a poison SQS body as failed rather than dropping it', () => {
    const messages = parseEvent({ Records: [sqsRecord('m-1', 'this is not json')] });
    expect(messages).toEqual([{ objects: [], messageId: 'm-1' }]);
  });

  it('handles an EventBridge Object Created event without decoding the key', () => {
    const messages = parseEvent({
      'detail-type': 'Object Created',
      detail: { bucket: { name: 'acme-logs' }, object: { key: 'logs/my file.log', size: 9 } },
    });
    expect(messages[0]?.objects[0]?.key).toBe('logs/my file.log');
  });

  it('keeps keys and retry ids for EventBridge and S3 notifications in SQS', async () => {
    const created = eventBridgeCreated('logs/a+b %23.log');
    const messages = parseEvent({
      Records: [
        sqsRecord('m-1', { Records: [s3Record('logs/a+b+%23.log')] }),
        sqsRecord('m-2', created),
        sqsRecord('m-3', { ...created, 'detail-type': 'Object Deleted' }),
      ],
    });
    expect(messages.map((m) => [m.messageId, m.objects[0]?.key])).toEqual([
      ['m-1', 'logs/a b #.log'],
      ['m-2', 'logs/a+b %23.log'],
    ]);
    const outcome = await processMessages(messages, (ref) =>
      ref.key === 'logs/a+b %23.log'
        ? Promise.reject(new PermanentError('failed to read object'))
        : Promise.resolve(1),
    );
    expect(toResponse(outcome)).toEqual({ batchItemFailures: [{ itemIdentifier: 'm-2' }] });
  });

  it('yields no work for a removal notification', () => {
    // The object is already gone, so acting on it can only produce a NoSuchKey
    // and a misleading log line.
    expect(parseEvent({ Records: [removalRecord('gone.log')] })).toEqual([]);
  });

  it('acknowledges an SQS-wrapped removal rather than failing it', () => {
    // Nothing to do is a success. Failing it would send every delete in the
    // bucket to the dead-letter queue.
    const event = { Records: [sqsRecord('m-1', { Records: [removalRecord('gone.log')] })] };
    expect(parseEvent(event)).toEqual([]);
  });

  it('ignores an EventBridge delete rather than calling it an unknown shape', () => {
    const event = {
      'detail-type': 'Object Deleted',
      detail: { bucket: { name: 'acme-logs' }, object: { key: 'gone.log' } },
    };
    expect(parseEvent(event)).toEqual([]);
  });

  it('tolerates a missing size on a create event', () => {
    const record = s3Record('a.log');
    delete (record['s3'] as { object: Record<string, unknown> }).object['size'];
    const messages = parseEvent({ Records: [record] });
    expect(messages[0]?.objects[0]?.sizeBytes).toBeUndefined();
  });

  it('reports a non-string SQS body as failed rather than dropping it', () => {
    // A skip here would have Lambda delete the message as handled, so a
    // malformed record would vanish without reaching the DLQ.
    const messages = parseEvent({ Records: [{ eventSource: 'aws:sqs', messageId: 'm-1' }] });
    expect(messages).toEqual([{ objects: [], messageId: 'm-1' }]);
  });

  it('reports an SQS body that is JSON but not an object as failed', () => {
    const messages = parseEvent({ Records: [sqsRecord('m-1', [1, 2, 3])] });
    expect(messages).toEqual([{ objects: [], messageId: 'm-1' }]);
  });

  it('throws a permanent error on an unrecognised event', () => {
    expect(() => parseEvent({ someOtherTrigger: true })).toThrow(PermanentError);
  });
});

describe('safe diagnostics', () => {
  const marker = 'fixture-value';

  it.each([
    {
      kind: 'parse',
      cause: new ParseError(marker.repeat(100)),
      classification: 'permanent',
      reason: /parsed/,
    },
    {
      kind: 'configuration',
      cause: new ConfigError(marker),
      classification: 'permanent',
      reason: /configuration/,
    },
    {
      kind: 'retryable',
      cause: new RetryableError(marker),
      classification: 'retryable',
      reason: /temporary/,
    },
    {
      kind: 'unexpected',
      cause: Object.assign(new Error(marker), { name: marker }),
      classification: 'retryable',
      reason: /investigate/,
    },
  ])('writes a bounded reason for a $kind failure', async ({ cause, classification, reason }) => {
    const messageId = `${marker}-delivery`;
    const event = {
      Records: [sqsRecord(messageId, { Records: [s3Record(`${marker}-key`, `${marker}-bucket`)] })],
    };
    const { lines, restore } = captureStdout();
    try {
      const outcome = await processMessages(parseEvent(event), () => Promise.reject(cause));
      expect(toResponse(outcome)).toEqual({ batchItemFailures: [{ itemIdentifier: messageId }] });
    } finally {
      restore();
    }

    expect(lines).toHaveLength(1);
    const line = lines[0] ?? '';
    const entry = JSON.parse(line) as { failure_class?: string; reason?: string };
    expect(entry.failure_class).toBe(classification);
    expect(entry.reason).toMatch(reason);
    expect(Buffer.byteLength(entry.reason ?? '')).toBeLessThanOrEqual(256);
    expect(line).not.toContain(marker);
  });

  it('reports a malformed SQS notification without logging its contents', async () => {
    const messageId = `${marker}-delivery`;
    const { lines, restore } = captureStdout();
    try {
      const messages = parseEvent({ Records: [sqsRecord(messageId, `${marker} is not JSON`)] });
      const outcome = await processMessages(messages, () => Promise.resolve(0));
      expect(toResponse(outcome)).toEqual({ batchItemFailures: [{ itemIdentifier: messageId }] });
    } finally {
      restore();
    }

    expect(lines).toHaveLength(1);
    expect(lines[0]).not.toContain(marker);
  });
});

describe('processMessages', () => {
  const ref = (key: string): S3ObjectRef => ({ bucket: 'b', key });

  it('counts successes', async () => {
    const outcome = await processMessages([{ objects: [ref('k')], messageId: 'm-1' }], () =>
      Promise.resolve(7),
    );
    expect(outcome.linesShipped).toBe(7);
    expect(outcome.objectsProcessed).toBe(1);
    expect(outcome.failedMessageIds).toEqual([]);
  });

  it('fails only the message that owns the bad object', async () => {
    const outcome = await processMessages(
      [
        { objects: [ref('good')], messageId: 'm-1' },
        { objects: [ref('bad')], messageId: 'm-2' },
        { objects: [ref('also-good')], messageId: 'm-3' },
      ],
      (candidate) =>
        candidate.key === 'bad' ? Promise.reject(new PermanentError('nope')) : Promise.resolve(1),
    );
    expect(outcome.failedMessageIds).toEqual(['m-2']);
    expect(outcome.objectsProcessed).toBe(2);
    expect(toResponse(outcome)).toEqual({ batchItemFailures: [{ itemIdentifier: 'm-2' }] });
  });

  it('stops early and fails the remainder when out of time', async () => {
    // A timeout kill returns no partial-failure response at all, so the whole
    // batch redelivers and every shipped line is duplicated.
    const context = {
      awsRequestId: 'r',
      functionName: 'f',
      getRemainingTimeInMillis: () => 1_000,
    };
    const outcome = await processMessages(
      [0, 1, 2].map((index) => ({ objects: [ref(`k${index}`)], messageId: `m-${index}` })),
      () => Promise.resolve(1),
      { context, timeBudgetMs: 15_000 },
    );
    expect(outcome.objectsProcessed).toBe(0);
    expect(outcome.failedMessageIds).toEqual(['m-0', 'm-1', 'm-2']);
  });

  it('fails a message that has an id and no objects', async () => {
    // This is how parseEvent reports a malformed SQS record: nothing to
    // process, and it must not be acknowledged.
    const outcome = await processMessages([{ objects: [], messageId: 'm-1' }], () =>
      Promise.resolve(0),
    );
    expect(outcome.failedMessageIds).toEqual(['m-1']);
    expect(outcome.objectsProcessed).toBe(0);
  });

  it('treats a message with no id and no objects as a no-op', async () => {
    const outcome = await processMessages([{ objects: [] }], () => Promise.resolve(0));
    expect(outcome.failedMessageIds).toEqual([]);
  });

  it('proceeds when there is time', async () => {
    const context = {
      awsRequestId: 'r',
      functionName: 'f',
      getRemainingTimeInMillis: () => 300_000,
    };
    const outcome = await processMessages(
      [{ objects: [ref('k')], messageId: 'm-1' }],
      () => Promise.resolve(3),
      { context },
    );
    expect(outcome.linesShipped).toBe(3);
    expect(outcome.failedMessageIds).toEqual([]);
  });
});

describe('direct delivery', () => {
  const ref = (key: string): S3ObjectRef => ({ bucket: 'b', key });
  const lowTimeContext = {
    awsRequestId: 'r',
    functionName: 'f',
    getRemainingTimeInMillis: () => 1_000,
  };

  it('rejects with the original error when a direct S3 object fails', async () => {
    const marker = 'fixture-value';
    const cause = new ParseError(`invalid JSON containing ${marker}`);
    const event = { Records: [s3Record(`${marker}-bad.jsonl`, `${marker}-bucket`)] };
    const { lines, restore } = captureStdout();
    try {
      await expect(processMessages(parseEvent(event), () => Promise.reject(cause))).rejects.toBe(
        cause,
      );
    } finally {
      restore();
    }

    expect(lines).toHaveLength(1);
    const line = lines[0] ?? '';
    const entry = JSON.parse(line) as {
      error_type?: string;
      failure_class?: string;
      reason?: string;
    };
    expect(entry.error_type).toBe('ParseError');
    expect(entry.failure_class).toBe('permanent');
    expect(entry.reason).toMatch(/parsed/);
    expect(line).not.toContain(marker);
  });

  it('rejects with the original error when a direct EventBridge object fails', async () => {
    const cause = new RetryableError('downstream unavailable');
    const event = eventBridgeCreated('logs/bad.log');
    await expect(processMessages(parseEvent(event), () => Promise.reject(cause))).rejects.toBe(
      cause,
    );
  });

  it.each([
    { label: 'S3', event: { Records: [s3Record('logs/good.log')] } },
    { label: 'EventBridge', event: eventBridgeCreated('logs/good.log') },
  ])('completes for a successful direct $label delivery', async ({ event }) => {
    const outcome = await processMessages(parseEvent(event), () => Promise.resolve(4));
    expect(outcome.objectsProcessed).toBe(1);
    expect(outcome.linesShipped).toBe(4);
    expect(toResponse(outcome)).toEqual({ batchItemFailures: [] });
  });

  it.each([
    { label: 'S3', event: { Records: [s3Record('logs/good.log')] } },
    { label: 'EventBridge', event: eventBridgeCreated('logs/good.log') },
  ])(
    'rejects with RetryableError when a direct $label delivery has no time budget left',
    async ({ event }) => {
      const handleObject = vi.fn(() => Promise.resolve(1));
      await expect(
        processMessages(parseEvent(event), handleObject, {
          context: lowTimeContext,
          timeBudgetMs: 15_000,
        }),
      ).rejects.toThrow(RetryableError);
      expect(handleObject).not.toHaveBeenCalled();
    },
  );

  it('rejects with RetryableError when time runs out before a later direct message', async () => {
    const handleObject = vi.fn(() => Promise.resolve(1));
    await expect(
      processMessages(
        [{ objects: [ref('queued.log')], messageId: 'm-1' }, { objects: [ref('direct.log')] }],
        handleObject,
        { context: lowTimeContext, timeBudgetMs: 15_000 },
      ),
    ).rejects.toThrow(RetryableError);
    expect(handleObject).not.toHaveBeenCalled();
  });

  it('treats an empty direct message as a no-op even when out of time', async () => {
    const handleObject = vi.fn(() => Promise.resolve(1));
    const outcome = await processMessages([{ objects: [] }], handleObject, {
      context: lowTimeContext,
      timeBudgetMs: 15_000,
    });
    expect(outcome.failedMessageIds).toEqual([]);
    expect(outcome.objectsProcessed).toBe(0);
    expect(handleObject).not.toHaveBeenCalled();
  });
});
