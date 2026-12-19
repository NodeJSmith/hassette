"""A built but not yet running Hassette root: its accessors, streams and loop binding."""

import pytest

from hassette.core.core import Hassette

# Accessors for the registries the root holds directly, which are not resource children.
REGISTRY_ACCESSORS = frozenset({"state_registry", "type_registry"})


class TestEventStreamsBeforeRun:
    """A built root's event streams are unopened until it runs, so they don't read as closed."""

    def test_event_streams_are_not_closed_before_run(self, test_config) -> None:
        h = Hassette(test_config)
        assert h.event_streams_closed is False


class TestServiceAccessors:
    """``Hassette(config)`` builds the whole tree, so every service accessor answers at once (spec 179)."""

    @pytest.mark.parametrize(
        ("accessor", "service"),
        [
            ("database_service", "DatabaseService"),
            ("scheduler_service", "SchedulerService"),
            ("bus_service", "BusService"),
            ("bus", "Bus"),
            ("state_proxy", "StateProxy"),
            ("api", "Api"),
            ("states", "StateManager"),
            ("session_manager", "SessionManager"),
            ("event_stream_service", "EventStreamService"),
            ("sync_executor_service", "SyncExecutorService"),
            ("command_executor", "CommandExecutor"),
            ("logging_service", "LoggingService"),
            ("runtime_query_service", "RuntimeQueryService"),
            ("telemetry_query_service", "TelemetryQueryService"),
            ("app_handler", "AppHandler"),
            ("websocket_service", "WebsocketService"),
            ("api_service", "ApiResource"),
            ("state_registry", "StateRegistry"),
            ("type_registry", "TypeRegistry"),
        ],
    )
    def test_accessor_answers_on_a_built_root(self, test_config, accessor: str, service: str) -> None:
        root = Hassette(test_config)
        instance = getattr(root, accessor)

        assert type(instance).__name__ == service
        assert getattr(root, accessor) is instance
        if accessor not in REGISTRY_ACCESSORS:
            assert instance in root.children


class TestLoopThreadId:
    def test_loop_thread_id_is_none_before_the_loop_is_bound(self, test_config) -> None:
        """loop_thread_id is None until bind_loop() captures the loop thread ident."""
        assert Hassette(test_config).loop_thread_id is None
