"""Shared building blocks for the Python reference examples.

Import from here, not from the submodules, so an example's imports stay stable
when internals move.

The core (config, log, loki, batching, errors) depends on the standard library
only. AWS helpers live in ``grafana_cloud_common.aws`` and are imported
separately, so a non-AWS example never pulls boto3 in.
"""

from .batching import StreamBatcher
from .config import LokiConfig, normalise_push_url
from .errors import (
    ConfigError,
    GrafanaCloudError,
    ParseError,
    PermanentError,
    RetryableError,
)
from .log import FieldLogger, configure, get_logger, sample_debug
from .loki import (
    BANNED_LABEL_NAMES,
    MAX_LABELS_PER_STREAM,
    LogEntry,
    LokiClient,
    RefreshableTokenProvider,
    Stream,
    StreamBatch,
    TokenProvider,
    group_by_labels,
    validate_labels,
)

__all__ = [
    "BANNED_LABEL_NAMES",
    "MAX_LABELS_PER_STREAM",
    "ConfigError",
    "FieldLogger",
    "GrafanaCloudError",
    "LogEntry",
    "LokiClient",
    "LokiConfig",
    "ParseError",
    "PermanentError",
    "RefreshableTokenProvider",
    "RetryableError",
    "Stream",
    "StreamBatch",
    "StreamBatcher",
    "TokenProvider",
    "configure",
    "get_logger",
    "group_by_labels",
    "normalise_push_url",
    "sample_debug",
    "validate_labels",
]
