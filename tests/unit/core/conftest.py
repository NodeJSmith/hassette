"""Shared fixtures and constants for tests/unit/core/.

Fixture definitions live in family-scoped modules alongside this file
(``_fixtures_*.py``) and are re-exported here so pytest's fixture discovery
and every ``from .conftest import ...`` in this directory's test files keep
working unchanged. See .claude/rules/tests-unit-core.md for the fixture inventory.
"""

from ._fixtures_app_lifecycle import (
    app_handler,
    app_handler_mock_hassette,
    app_state_payloads,
    assert_load_completed_count,
    failure_writes,
    fake_set_status,
    lifecycle_service,
    make_mock_app_instance,
    mock_app_instance,
    mock_factory,
    mock_hassette,
    mock_manifest,
    mock_registry,
    real_registry_service,
    serving_service,
    set_registry_apps,
    status_writes,
)
from ._fixtures_app_registry import make_app_instance, make_manifest_obj
from ._fixtures_blocking_io import make_blocking_io_hassette, make_marker_executor, restore_current_execution
from ._fixtures_bus_scheduler import attach_mock_scheduler, make_bus_service, make_scheduler_service
from ._fixtures_command_executor import (
    drain_spawned_tasks,
    init_executor,
    make_execute_job_cmd,
    make_executor,
    make_invocation,
    make_mock_cmd_listener,
    patch_command_executor_repository,
)
from ._fixtures_telemetry import (
    ONCE_LISTENER_NAME,
    TELEMETRY_TEST_DDL,
    assert_job_count,
    assert_listener_count,
    fetch_job_field,
    fetch_listener_field,
    insert_committed_execution,
    telemetry_db,
    telemetry_repo,
    telemetry_session_id,
)
from ._fixtures_websocket import (
    HA_CONFIG,
    cleanup_disconnected,
    last_sent_msg_id,
    run_cleanup,
    run_core_running_gate,
    serve_until_parked,
    stub_refused_attempts,
    websocket_service,
)

__all__ = [
    "HA_CONFIG",
    "ONCE_LISTENER_NAME",
    "TELEMETRY_TEST_DDL",
    "app_handler",
    "app_handler_mock_hassette",
    "app_state_payloads",
    "assert_job_count",
    "assert_listener_count",
    "assert_load_completed_count",
    "attach_mock_scheduler",
    "cleanup_disconnected",
    "drain_spawned_tasks",
    "failure_writes",
    "fake_set_status",
    "fetch_job_field",
    "fetch_listener_field",
    "init_executor",
    "insert_committed_execution",
    "last_sent_msg_id",
    "lifecycle_service",
    "make_app_instance",
    "make_blocking_io_hassette",
    "make_bus_service",
    "make_execute_job_cmd",
    "make_executor",
    "make_invocation",
    "make_manifest_obj",
    "make_marker_executor",
    "make_mock_app_instance",
    "make_mock_cmd_listener",
    "make_scheduler_service",
    "mock_app_instance",
    "mock_factory",
    "mock_hassette",
    "mock_manifest",
    "mock_registry",
    "patch_command_executor_repository",
    "real_registry_service",
    "restore_current_execution",
    "run_cleanup",
    "run_core_running_gate",
    "serve_until_parked",
    "serving_service",
    "set_registry_apps",
    "status_writes",
    "stub_refused_attempts",
    "telemetry_db",
    "telemetry_repo",
    "telemetry_session_id",
    "websocket_service",
]
