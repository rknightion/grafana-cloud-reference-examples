import { Readable } from 'node:stream';
import { gzipSync } from 'node:zlib';
import type { GetObjectCommandOutput } from '@aws-sdk/client-s3';
import { describe, expect, it } from 'vitest';

import { S3ObjectReader } from '../src/aws/s3.js';
import { ParseError } from '../src/errors.js';

async function read(body: Buffer, maxLineBytes?: number) {
  const client = {
    send() {
      return Promise.resolve({
        Body: Readable.from([body]),
        $metadata: {},
      } as GetObjectCommandOutput);
    },
  };
  const reader = new S3ObjectReader({
    client,
    ...(maxLineBytes === undefined ? {} : { maxLineBytes }),
  });
  const records = [];
  for await (const record of reader.lines({ bucket: 'b', key: 'a.log.gz' })) {
    records.push(record);
  }
  return records;
}

describe('S3ObjectReader', () => {
  it('counts bytes after gzip for the default line limit', async () => {
    const payload = 'x'.repeat(8 * 1024 * 1024 - 1) + 'é';
    await expect(read(gzipSync(payload))).rejects.toThrow(ParseError);
  });

  it('applies the line limit before reading the gzip trailer', async () => {
    const payload = gzipSync('x'.repeat(200_000)).subarray(0, -8);
    await expect(read(payload, 100)).rejects.toThrow(/maxLineBytes/);
  });

  it('resets the line limit for each record', async () => {
    const lines = Array.from({ length: 5000 }, (_, i) => `é${String(i).padStart(4, '0')}`);
    const records = await read(gzipSync(lines.join('\r\n')), 6);
    expect(records).toEqual(lines.map((line, i) => ({ recordNumber: i + 1, line })));
  });
});
