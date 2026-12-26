import type { GetSecretValueCommandOutput } from '@aws-sdk/client-secrets-manager';
import { describe, expect, it } from 'vitest';

import { CredentialProvider, parseSecret, type SecretsSender } from '../src/aws/credentials.js';
import { ConfigError } from '../src/errors.js';

function fakeSecretsManager(secretString: string): SecretsSender {
  return {
    send() {
      return Promise.resolve({
        SecretString: secretString,
        $metadata: {},
      } as GetSecretValueCommandOutput);
    },
  };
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
    const provider = new CredentialProvider('secret', { client: fakeSecretsManager(payload) });
    await expect(provider.resolve()).resolves.toEqual({ token: 'glc_example_token' });
    await expect(provider.token()).resolves.toBe('glc_example_token');
  });
});
