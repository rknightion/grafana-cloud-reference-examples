import type { GetSecretValueCommandOutput } from '@aws-sdk/client-secrets-manager';
import { describe, expect, it } from 'vitest';

import { CredentialProvider, parseSecret, type SecretsSender } from '../src/aws/credentials.js';
import type { LokiConfig } from '../src/config.js';
import { ConfigError, PermanentError, RetryableError } from '../src/errors.js';
import { entry, LokiClient, type FetchLike, type LokiRequestInit } from '../src/loki.js';

interface FakeSecretsManager {
  value: string;
  error: Error | undefined;
  callCount: number;
  client: SecretsSender;
}

function fakeSecretsManager(secretString: string): FakeSecretsManager {
  const state: FakeSecretsManager = {
    value: secretString,
    error: undefined,
    callCount: 0,
    client: {
      send() {
        state.callCount += 1;
        if (state.error !== undefined) {
          return Promise.reject(state.error);
        }
        return Promise.resolve({
          SecretString: state.value,
          $metadata: {},
        } as GetSecretValueCommandOutput);
      },
    },
  };
  return state;
}

function lokiConfig(overrides: Partial<LokiConfig> = {}): LokiConfig {
  return {
    pushUrl: 'https://logs-prod-012.grafana.net/loki/api/v1/push',
    tenantId: '123456',
    credentialsSecretId: undefined,
    token: undefined,
    staticLabels: {},
    batchMaxLines: 3,
    batchMaxBytes: 1_000_000,
    requestTimeoutSeconds: 1,
    maxRetries: 3,
    compress: false,
    ...overrides,
  };
}

function scriptedFetch(
  script: Array<number | { status: number; headers?: Record<string, string>; body?: string }>,
): { fetchImpl: FetchLike; recorded: LokiRequestInit[] } {
  const recorded: LokiRequestInit[] = [];
  const fetchImpl: FetchLike = (_url, init) => {
    recorded.push(init);
    const next = script.shift();
    if (next === undefined) throw new Error('scripted fetch ran out of responses');
    if (typeof next === 'number') {
      return Promise.resolve(new Response(null, { status: next }));
    }
    return Promise.resolve(
      new Response(next.body ?? null, { status: next.status, headers: next.headers ?? {} }),
    );
  };
  return { fetchImpl, recorded };
}

function basicAuth(tenantId: string, token: string): string {
  return `Basic ${Buffer.from(`${tenantId}:${token}`).toString('base64')}`;
}

describe('parseSecret', () => {
  it('accepts a bare token', () => {
    expect(parseSecret('  glc_abc123  ')).toEqual({ token: 'glc_abc123' });
  });

  it('accepts the documented JSON shape', () => {
    expect(parseSecret('{"tenant_id":"123456","token":"glc_abc"}')).toEqual({
      token: 'glc_abc',
      tenantId: '123456',
    });
  });

  it.each([
    'token',
    'loki_token',
    'password',
    'api_key',
    'grafana_cloud_token',
    'access_policy_token',
  ])('accepts the token under %s', (key) => {
    expect(parseSecret(JSON.stringify({ [key]: 'glc_abc' })).token).toBe('glc_abc');
  });

  it('accepts a vended telemetry secret with access_policy_token', () => {
    const payload = JSON.stringify({
      stack_slug: 'demo',
      stack_region: 'prod-us-east-0',
      access_policy_name: 'demo-telemetry-publisher',
      access_policy_token: 'glc_example_token',
    });
    expect(parseSecret(payload)).toEqual({ token: 'glc_example_token' });
  });

  it('prefers existing token keys before access_policy_token', () => {
    const payload = JSON.stringify({
      grafana_cloud_token: 'glc_primary',
      access_policy_token: 'glc_vended',
    });
    expect(parseSecret(payload).token).toBe('glc_primary');
  });

  it.each(['tenant_id', 'username', 'user', 'instance_id', 'loki_user'])(
    'accepts the tenant under %s',
    (key) => {
      expect(parseSecret(JSON.stringify({ token: 't', [key]: '99' })).tenantId).toBe('99');
    },
  );

  it('rejects an empty secret', () => {
    expect(() => parseSecret('   ')).toThrow(ConfigError);
  });

  it('rejects a JSON array', () => {
    expect(() => parseSecret('["glc_abc"]')).toThrow(/must be an object/);
  });

  it('rejects JSON with no token and lists access_policy_token', () => {
    expect(() => parseSecret('{"tenant_id":"123456"}')).toThrow(/access_policy_token/);
  });
});

describe('CredentialProvider', () => {
  it('resolves a vended telemetry secret containing access_policy_token', async () => {
    const payload = JSON.stringify({
      stack_slug: 'demo',
      stack_region: 'prod-us-east-0',
      access_policy_name: 'demo-telemetry-publisher',
      access_policy_token: 'glc_example_token',
    });
    const secrets = fakeSecretsManager(payload);
    const provider = new CredentialProvider('secret', { client: secrets.client });
    await expect(provider.resolve()).resolves.toEqual({ token: 'glc_example_token' });
    await expect(provider.token()).resolves.toBe('glc_example_token');
  });

  it('clears the stale cache when a forced refresh fails', async () => {
    const secrets = fakeSecretsManager('{"token":"glc_v1"}');
    const provider = new CredentialProvider('secret', { client: secrets.client });
    await expect(provider.token()).resolves.toBe('glc_v1');

    const throttle = new Error('throttled');
    throttle.name = 'ThrottlingException';
    secrets.error = throttle;
    await expect(provider.token({ force: true })).rejects.toThrow(RetryableError);

    secrets.error = undefined;
    secrets.value = '{"token":"glc_v2"}';
    await expect(provider.token()).resolves.toBe('glc_v2');
    expect(secrets.callCount).toBe(3);
  });
});

function authCheckingFetch(
  initialAuth: string,
  rejectStatus: number,
): { fetchImpl: FetchLike; authorizations: string[]; setExpectedAuth: (auth: string) => void } {
  let expectedAuth = initialAuth;
  const authorizations: string[] = [];
  const fetchImpl: FetchLike = (_url, init) => {
    const auth = init.headers['authorization'] ?? '';
    authorizations.push(auth);
    const status = auth === expectedAuth ? 204 : rejectStatus;
    return Promise.resolve(new Response(null, { status }));
  };
  return {
    fetchImpl,
    authorizations,
    setExpectedAuth: (auth: string) => {
      expectedAuth = auth;
    },
  };
}

describe('LokiClient credential rotation', () => {
  const batch = [[{ service_name: 'test' }, [entry('a', undefined, 1n)]] as const];

  it.each([401, 403])(
    'recovers from HTTP %i by forcing a secret refresh after rotation',
    async (status) => {
      const secrets = fakeSecretsManager('{"token":"glc_v1"}');
      const provider = new CredentialProvider('secret', { client: secrets.client });
      const cfg = lokiConfig();
      const server = authCheckingFetch(basicAuth(cfg.tenantId, 'glc_v1'), status);
      const client = new LokiClient(cfg, provider.token, server.fetchImpl);

      await expect(client.push(batch)).resolves.toBe(1);
      expect(secrets.callCount).toBe(1);

      // Rotate the token on both Loki and Secrets Manager before the cache TTL expires.
      secrets.value = '{"token":"glc_v2"}';
      server.setExpectedAuth(basicAuth(cfg.tenantId, 'glc_v2'));

      await expect(client.push(batch)).resolves.toBe(1);
      expect(secrets.callCount).toBe(2);
      expect(server.authorizations).toEqual([
        basicAuth(cfg.tenantId, 'glc_v1'),
        basicAuth(cfg.tenantId, 'glc_v1'),
        basicAuth(cfg.tenantId, 'glc_v2'),
      ]);
    },
  );

  it.each([401, 403])(
    'refreshes once on double HTTP %i after rotation then fails permanently',
    async (status) => {
      const secrets = fakeSecretsManager('{"token":"glc_v1"}');
      const provider = new CredentialProvider('secret', { client: secrets.client });
      const { fetchImpl, recorded } = scriptedFetch([204, status, status]);
      const cfg = lokiConfig();
      const client = new LokiClient(cfg, provider.token, fetchImpl);

      await expect(client.push(batch)).resolves.toBe(1);
      secrets.value = '{"token":"glc_v2"}';

      await expect(client.push(batch)).rejects.toThrow(PermanentError);
      expect(secrets.callCount).toBe(2);
      expect(recorded.map((req) => req.headers['authorization'])).toEqual([
        basicAuth(cfg.tenantId, 'glc_v1'),
        basicAuth(cfg.tenantId, 'glc_v1'),
        basicAuth(cfg.tenantId, 'glc_v2'),
      ]);
    },
  );

  it('picks up a rotated secret on successful pushes after TTL expiry', async () => {
    const secrets = fakeSecretsManager('{"token":"glc_v1"}');
    const provider = new CredentialProvider('secret', { ttlSeconds: 0, client: secrets.client });
    const { fetchImpl, recorded } = scriptedFetch([204, 204]);
    const cfg = lokiConfig();
    const client = new LokiClient(cfg, provider.token, fetchImpl);

    await expect(client.push(batch)).resolves.toBe(1);
    secrets.value = '{"token":"glc_v2"}';
    await expect(client.push(batch)).resolves.toBe(1);

    expect(secrets.callCount).toBe(2);
    expect(recorded.map((req) => req.headers['authorization'])).toEqual([
      basicAuth(cfg.tenantId, 'glc_v1'),
      basicAuth(cfg.tenantId, 'glc_v2'),
    ]);
  });

  it('reuses the cached secret on a 429 retry without refetching', async () => {
    const secrets = fakeSecretsManager('{"token":"glc_v1"}');
    const provider = new CredentialProvider('secret', { client: secrets.client });
    const { fetchImpl } = scriptedFetch([
      { status: 429, headers: { 'retry-after': '0' }, body: 'slow down' },
      204,
    ]);
    const client = new LokiClient(lokiConfig(), provider.token, fetchImpl);

    await expect(client.push(batch)).resolves.toBe(1);
    expect(secrets.callCount).toBe(1);
  });

  it('forces a secret refresh when a 401 follows a transient 503', async () => {
    const secrets = fakeSecretsManager('{"token":"glc_v1"}');
    const provider = new CredentialProvider('secret', { client: secrets.client });
    const { fetchImpl, recorded } = scriptedFetch([
      204,
      { status: 503, headers: { 'retry-after': '0' }, body: 'down' },
      401,
      204,
    ]);
    const cfg = lokiConfig();
    const client = new LokiClient(cfg, provider.token, fetchImpl);

    await expect(client.push(batch)).resolves.toBe(1);
    secrets.value = '{"token":"glc_v2"}';
    await expect(client.push(batch)).resolves.toBe(1);

    expect(secrets.callCount).toBe(2);
    expect(recorded.map((req) => req.headers['authorization'])).toEqual([
      basicAuth(cfg.tenantId, 'glc_v1'),
      basicAuth(cfg.tenantId, 'glc_v1'),
      basicAuth(cfg.tenantId, 'glc_v1'),
      basicAuth(cfg.tenantId, 'glc_v2'),
    ]);
  });
});
