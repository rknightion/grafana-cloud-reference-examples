from __future__ import annotations

from base64 import b64encode
from typing import Any

import pytest
from botocore.exceptions import ClientError

from grafana_cloud_common.aws.credentials import (
    CredentialProvider,
    GrafanaCloudCredential,
    parse_secret,
)
from grafana_cloud_common.config import LokiConfig
from grafana_cloud_common.errors import ConfigError, PermanentError, RetryableError
from grafana_cloud_common.loki import LogEntry, LokiClient
from grafana_cloud_common.testing import FakeOpener, http_error


def client_error(code: str) -> ClientError:
    """A real ClientError, because Secrets Manager does not model AccessDenied or
    Throttling as named exception classes - they arrive as this."""
    # Typed as Any because the boto3 stubs require the full ResponseMetadata
    # TypedDict, and a test does not need HostId or RetryAttempts to be real.
    response: Any = {"Error": {"Code": code, "Message": code}}
    return ClientError(response, "GetSecretValue")


class FakeSecretsManager:
    def __init__(self, value: str | None = None, raises: Exception | None = None) -> None:
        self.value = value
        self.raises = raises
        self.call_count = 0

    def get_secret_value(self, **_: Any) -> dict[str, Any]:
        self.call_count += 1
        if self.raises is not None:
            raise self.raises
        return {"SecretString": self.value}


class TestParseSecret:
    def test_accepts_a_bare_token(self) -> None:
        """What a customer produces when they paste a token into the console
        without choosing key/value."""
        assert parse_secret("  glc_abc123  ").token == "glc_abc123"

    def test_accepts_the_documented_json_shape(self) -> None:
        credential = parse_secret('{"tenant_id":"123456","token":"glc_abc"}')
        assert credential == parse_secret('{"tenant_id":"123456","token":"glc_abc"}')
        assert credential.token == "glc_abc"
        assert credential.tenant_id == "123456"

    @pytest.mark.parametrize(
        "key",
        [
            "token",
            "loki_token",
            "password",
            "api_key",
            "grafana_cloud_token",
            "access_policy_token",
        ],
    )
    def test_accepts_the_token_under_any_common_key(self, key: str) -> None:
        assert parse_secret(f'{{"{key}":"glc_abc"}}').token == "glc_abc"

    def test_accepts_vended_telemetry_secret_with_access_policy_token(self) -> None:
        payload = (
            '{"stack_slug":"demo","stack_region":"prod-us-east-0",'
            '"access_policy_name":"demo-telemetry-publisher",'
            '"access_policy_token":"glc_example_token"}'
        )
        assert parse_secret(payload) == GrafanaCloudCredential(
            token="glc_example_token", tenant_id=None
        )

    def test_existing_token_keys_take_precedence_over_access_policy_token(self) -> None:
        payload = '{"grafana_cloud_token":"glc_primary","access_policy_token":"glc_vended"}'
        assert parse_secret(payload).token == "glc_primary"

    @pytest.mark.parametrize("key", ["username", "user", "instance_id", "loki_user"])
    def test_accepts_the_tenant_under_any_common_key(self, key: str) -> None:
        secret = f'{{"token":"t","{key}":"99"}}'
        assert parse_secret(secret).tenant_id == "99"

    def test_rejects_an_empty_secret(self) -> None:
        with pytest.raises(ConfigError, match="is empty"):
            parse_secret("   ")

    def test_rejects_json_with_no_token(self) -> None:
        with pytest.raises(ConfigError, match="access_policy_token"):
            parse_secret('{"tenant_id":"123456"}')

    def test_rejects_a_json_array(self) -> None:
        with pytest.raises(ConfigError, match="must be an object"):
            parse_secret('["glc_abc"]')


class TestCredentialProvider:
    def test_requires_a_source(self) -> None:
        with pytest.raises(ConfigError, match="secret id or a static token"):
            CredentialProvider(None)

    def test_a_static_token_never_calls_aws(self) -> None:
        provider = CredentialProvider(None, static_token="glc_local")
        assert provider.token() == "glc_local"

    def test_resolves_vended_telemetry_secret_with_access_policy_token(self) -> None:
        payload = (
            '{"stack_slug":"demo","stack_region":"prod-us-east-0",'
            '"access_policy_name":"demo-telemetry-publisher",'
            '"access_policy_token":"glc_example_token"}'
        )
        provider = CredentialProvider("secret", client=FakeSecretsManager(payload))
        assert provider.resolve() == GrafanaCloudCredential(
            token="glc_example_token", tenant_id=None
        )
        assert provider.token() == "glc_example_token"

    def test_caches_within_the_ttl(self) -> None:
        client = FakeSecretsManager('{"token":"glc_abc"}')
        provider = CredentialProvider("secret", client=client)
        assert provider.token() == "glc_abc"
        assert provider.token() == "glc_abc"
        assert client.call_count == 1

    def test_a_zero_ttl_refetches_so_a_rotation_is_picked_up(self) -> None:
        client = FakeSecretsManager('{"token":"glc_abc"}')
        provider = CredentialProvider("secret", ttl_seconds=0.0, client=client)
        provider.token()
        provider.token()
        assert client.call_count == 2

    def test_invalidate_forces_a_refetch(self) -> None:
        client = FakeSecretsManager('{"token":"glc_abc"}')
        provider = CredentialProvider("secret", client=client)
        provider.token()
        provider.invalidate()
        provider.token()
        assert client.call_count == 2

    def test_forced_refresh_failure_clears_stale_cache(self) -> None:
        client = FakeSecretsManager('{"token":"glc_v1"}')
        provider = CredentialProvider("secret", client=client)
        assert provider.token() == "glc_v1"

        client.raises = client_error("ThrottlingException")
        with pytest.raises(RetryableError):
            provider.token(force=True)

        client.raises = None
        client.value = '{"token":"glc_v2"}'
        assert provider.token() == "glc_v2"
        assert client.call_count == 3

    def test_a_missing_secret_is_permanent(self) -> None:
        client = FakeSecretsManager(raises=client_error("ResourceNotFoundException"))
        provider = CredentialProvider("secret", client=client)
        with pytest.raises(PermanentError, match="does not exist"):
            provider.token()

    def test_access_denied_names_the_two_permissions_it_needs(self) -> None:
        """AccessDeniedException is not a modelled Secrets Manager exception, so a
        handler written against client.exceptions.AccessDeniedException raises
        AttributeError instead of reporting the real problem."""
        client = FakeSecretsManager(raises=client_error("AccessDeniedException"))
        provider = CredentialProvider("secret", client=client)
        with pytest.raises(PermanentError, match="kms:Decrypt"):
            provider.token()

    @pytest.mark.parametrize(
        "code", ["ThrottlingException", "InternalServiceError", "LimitExceededException"]
    )
    def test_transient_failures_are_retryable(self, code: str) -> None:
        client = FakeSecretsManager(raises=client_error(code))
        provider = CredentialProvider("secret", client=client)
        with pytest.raises(RetryableError):
            provider.token()

    def test_an_unknown_code_is_retryable_rather_than_fatal(self) -> None:
        client = FakeSecretsManager(raises=client_error("SomethingNew"))
        provider = CredentialProvider("secret", client=client)
        with pytest.raises(RetryableError, match="SomethingNew"):
            provider.token()


def _basic_auth(tenant_id: str, token: str) -> str:
    return f"Basic {b64encode(f'{tenant_id}:{token}'.encode()).decode()}"


class _AuthCheckingOpener:
    """Accepts only the currently active token, rejecting anything else with ``reject_status``."""

    def __init__(self, expected_auth: str, *, reject_status: int) -> None:
        self.expected_auth = expected_auth
        self.reject_status = reject_status
        self.authorizations: list[str] = []

    def open(self, request: Any, timeout: float | None = None) -> Any:
        auth = str(request.headers.get("Authorization", ""))
        self.authorizations.append(auth)
        if auth != self.expected_auth:
            raise http_error(self.reject_status)
        return FakeOpener([204]).open(request, timeout=timeout)


class TestLokiClientCredentialRotation:
    @pytest.mark.parametrize("status", [401, 403])
    def test_recovers_from_auth_rejection_by_forcing_a_secret_refresh(
        self, config: LokiConfig, status: int
    ) -> None:
        """A warm client holding a cached token must bypass the provider cache on
        a first-attempt 401/403 so a rotated secret is picked up immediately."""
        secrets = FakeSecretsManager('{"token":"glc_v1"}')
        provider = CredentialProvider("secret", client=secrets)
        opener = _AuthCheckingOpener(_basic_auth(config.tenant_id, "glc_v1"), reject_status=status)
        subject = LokiClient(config, provider.token, opener=opener)
        batch = [({"service_name": "x"}, [LogEntry(1, "a")])]

        assert subject.push(batch) == 1
        assert secrets.call_count == 1

        # Rotate the token on both Loki and Secrets Manager before the cache TTL expires.
        secrets.value = '{"token":"glc_v2"}'
        opener.expected_auth = _basic_auth(config.tenant_id, "glc_v2")

        assert subject.push(batch) == 1
        assert secrets.call_count == 2
        assert opener.authorizations == [
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v2"),
        ]

    @pytest.mark.parametrize("status", [401, 403])
    def test_double_auth_rejection_refreshes_secret_once_then_raises_permanent(
        self, config: LokiConfig, status: int
    ) -> None:
        secrets = FakeSecretsManager('{"token":"glc_v1"}')
        provider = CredentialProvider("secret", client=secrets)
        opener = FakeOpener([204, http_error(status), http_error(status)])
        subject = LokiClient(config, provider.token, opener=opener)
        batch = [({"service_name": "x"}, [LogEntry(1, "a")])]

        assert subject.push(batch) == 1
        secrets.value = '{"token":"glc_v2"}'

        with pytest.raises(PermanentError, match="logs:write"):
            subject.push(batch)

        assert secrets.call_count == 2
        assert [r.headers["authorization"] for r in opener.recorded] == [
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v2"),
        ]

    def test_successful_pushes_pick_up_a_rotated_secret_after_ttl_expiry(
        self, config: LokiConfig
    ) -> None:
        secrets = FakeSecretsManager('{"token":"glc_v1"}')
        provider = CredentialProvider("secret", ttl_seconds=0.0, client=secrets)
        opener = FakeOpener([204, 204])
        subject = LokiClient(config, provider.token, opener=opener)
        batch = [({"service_name": "x"}, [LogEntry(1, "a")])]

        assert subject.push(batch) == 1
        secrets.value = '{"token":"glc_v2"}'
        assert subject.push(batch) == 1

        assert secrets.call_count == 2
        assert [r.headers["authorization"] for r in opener.recorded] == [
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v2"),
        ]

    def test_rate_limit_retry_does_not_force_a_secret_refetch(self, config: LokiConfig) -> None:
        secrets = FakeSecretsManager('{"token":"glc_v1"}')
        provider = CredentialProvider("secret", client=secrets)
        opener = FakeOpener([http_error(429, retry_after="0"), 204])
        subject = LokiClient(config, provider.token, opener=opener)
        batch = [({"service_name": "x"}, [LogEntry(1, "a")])]

        assert subject.push(batch) == 1
        assert secrets.call_count == 1

    def test_auth_rejection_after_transient_error_still_forces_a_secret_refresh(
        self, config: LokiConfig
    ) -> None:
        secrets = FakeSecretsManager('{"token":"glc_v1"}')
        provider = CredentialProvider("secret", client=secrets)
        opener = FakeOpener([204, http_error(503, retry_after="0"), http_error(401), 204])
        subject = LokiClient(config, provider.token, opener=opener)
        batch = [({"service_name": "x"}, [LogEntry(1, "a")])]

        assert subject.push(batch) == 1
        secrets.value = '{"token":"glc_v2"}'
        assert subject.push(batch) == 1

        assert secrets.call_count == 2
        assert [r.headers["authorization"] for r in opener.recorded] == [
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v1"),
            _basic_auth(config.tenant_id, "glc_v2"),
        ]
