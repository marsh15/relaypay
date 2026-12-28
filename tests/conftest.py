"""Shared pytest configuration: fresh databases per run and Hypothesis profiles."""

import os
import zlib
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

# Imported so that pytest registers them: a conftest below the root cannot use ``pytest_plugins``.
from tests.support.fresh_databases import (  # noqa: F401
    pytest_collection_modifyitems,
    pytest_configure,
    pytest_configure_node,
)

# `ci` is deterministic and fast enough for every PR. `nightly` explores widely and
# randomly. Select with HYPOTHESIS_PROFILE=nightly (the default is `ci`).
settings.register_profile(
    "ci",
    derandomize=True,
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
    database=None,
)
settings.register_profile(
    "nightly",
    max_examples=500,
    deadline=None,
    derandomize=False,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """With ``TEST_SHARD=2/3``, collect only the second third of the test files.

    The path decides the shard, so every file belongs to exactly one and a new file needs no list.
    """
    shard = os.environ.get("TEST_SHARD")
    if not shard or not collection_path.name.startswith("test_") or collection_path.is_dir():
        return None
    index, total = (int(part) for part in shard.split("/"))
    path = collection_path.relative_to(config.rootpath).as_posix()
    return True if zlib.crc32(path.encode()) % total != index - 1 else None
