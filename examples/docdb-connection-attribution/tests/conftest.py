"""Shared fixtures; handler tests patch network clients before importing the entry point."""

from __future__ import annotations

import pytest
from docdb_fakes import FakeDynamoDB


@pytest.fixture
def ddb() -> FakeDynamoDB:
    return FakeDynamoDB()
