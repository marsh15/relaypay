"""Shared pytest configuration: fresh databases per run and Hypothesis profiles."""

import os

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
