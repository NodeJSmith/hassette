"""Hermetic config factory for hassette test suites.

Exposes :func:`make_test_config` for end users who need a minimal
``HassetteConfig`` without TOML files or env vars.
"""

from pathlib import Path
from typing import Any

from hassette.config.config import HassetteConfig
from hassette.testing._hermetic import HermeticSources

TEST_TOKEN = "test-token"
TEST_BASE_URL = "http://test.invalid:8123"
TEST_WS_URL = "ws://test.invalid:8123/api/websocket"
TEST_SOURCE_LOCATION = "test.py:1"

# Bearer token used across the web-API auth test suites (integration + e2e) to build a
# `create_fastapi_app(..., auth_token=...)` instance and mint matching session cookies.
# Distinct from TEST_TOKEN above, which is the HA connection token used by make_test_config.
WEB_API_TEST_TOKEN = "test-token-value"

# Matches the `session_ttl` override the web-API auth tests apply to `config.web_api` before
# minting or verifying session cookies.
TEST_SESSION_TTL = 3600

DEFAULT_TEST_APP_KEY = "test_app"
DEFAULT_TEST_INSTANCE_NAME = "instance_0"
TEST_EPOCH_A = 1_234_567_890.0
TEST_EPOCH_B = 1_700_000_000.0
TEST_ISO_TIMESTAMP = "2024-01-01T00:00:00.000000"
"""ISO-format counterpart to TEST_EPOCH_* for DB rows whose timestamp columns are TEXT
(e.g. app_manifests.created_at/updated_at) rather than epoch floats."""

LATEST_MIGRATION_VERSION = 32
"""PRAGMA user_version after a fresh DB is migrated to head. Bump alongside adding a new
numbered file to migrations_sql/."""

# Shutdown budget for a directly-constructed SyncExecutor's `shutdown_pool(timeout=...)`
# at test teardown. Generous relative to test workloads so it never masks a real hang.
TEST_SYNC_EXECUTOR_SHUTDOWN_TIMEOUT_SECONDS = 5.0

# Shared by hassette.testing._reset and hassette.testing._harness_support (Timeouts.WAIT_FOR_READY)
# for waiting on StateProxy initial state capability during test setup/reset, and by app_harness.py as
# the startup timeout of the app under test (a whole-second config field). Lives here rather
# than in either of those two modules because _harness.py imports _reset.py at load time, so a
# constant defined in either one and imported by the other would form a circular import.
WAIT_FOR_READY_TIMEOUT_SECONDS: float = 5.0

# Matches the production default shared by LifecycleConfig.event_handler_timeout_seconds and
# SchedulerConfig.job_timeout_seconds. Bus- and scheduler-dispatch tests use it as the stand-in
# "config default" their per-listener/per-job overrides are resolved against, so the value is
# named once instead of repeated as a bare literal across those files.
TEST_CONFIG_TIMEOUT_SECONDS = 600.0


class HermeticHassetteConfig(HermeticSources, HassetteConfig):
    """HassetteConfig that reads only the values `make_test_config` gives it.

    Unlike HassetteConfig, it forbids unknown keys, so a stale flat field name (one that is now nested)
    fails loudly instead of being kept as an extra.
    """

    model_config = HassetteConfig.model_config.copy() | {"extra": "forbid"}


def make_test_config(*, data_dir: Path | str, **overrides: Any) -> HassetteConfig:
    """Create a minimal :class:`~hassette.config.config.HassetteConfig` for testing.

    No TOML file, no env file, no CLI args — only the provided overrides are
    read. All Pydantic validation still runs.

    Defaults:
        - ``token``: ``"test-token"`` (stored as ``SecretStr``; read via
          ``config.token.get_secret_value()``)
        - ``base_url``: ``"http://test.invalid:8123"`` (unreachable by design)
        - ``web_api``: ``{"run": False}``

    Overrides are merged on top of these defaults before validation. Nested
    group overrides can be passed as dicts or model instances::

        make_test_config(data_dir=tmp_path, database={"retention_days": 60})
        make_test_config(data_dir=tmp_path, database=DatabaseConfig(retention_days=60))

    Args:
        data_dir: Directory for Hassette data (app stores, etc.). In pytest, pass
            ``tmp_path`` from the built-in ``tmp_path`` fixture::

                def test_something(tmp_path):
                    config = make_test_config(data_dir=tmp_path)

        **overrides: Any ``HassetteConfig`` field values to override. Nested
            group fields may be passed as dicts or model instances.

    Returns:
        A validated :class:`~hassette.config.config.HassetteConfig` instance.

    Example::

        config = make_test_config(data_dir=tmp_path)
        config = make_test_config(data_dir=tmp_path, base_url="http://192.168.1.1:8123")
        config = make_test_config(data_dir=tmp_path, database={"retention_days": 60})
    """
    defaults: dict[str, Any] = {
        "token": TEST_TOKEN,
        "base_url": TEST_BASE_URL,
        "data_dir": data_dir,
        "web_api": {"run": False},
    }
    merged = {**defaults, **overrides}

    # no config files: the hermetic sources ignore them, and the file watcher and .env import must too.
    # pyright synthesizes the subclass's __init__ from its fields and misses HassetteConfig.__init__'s parameters.
    return HermeticHassetteConfig(config_file=[], env_file=[], **merged)  # pyright: ignore[reportCallIssue]
