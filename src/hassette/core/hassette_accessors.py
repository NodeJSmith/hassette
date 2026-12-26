import typing

from hassette.utils.url_utils import build_rest_url, build_ws_url

from .event_stream_service import ChannelState

if typing.TYPE_CHECKING:
    import asyncio

    from hassette.api import Api
    from hassette.bus import Bus
    from hassette.config import HassetteConfig
    from hassette.conversion import StateRegistry, TypeRegistry
    from hassette.state_manager import StateManager

    from .api_resource import ApiResource
    from .api_write_recorder import ApiWriteRecorder
    from .app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
    from .app_lifecycle.handler import AppHandler
    from .bus_service import BusService
    from .command_executor import CommandExecutor
    from .database.service import DatabaseService
    from .database.session_manager import SessionManager
    from .database.telemetry.query_service import TelemetryQueryService
    from .event_stream_service import EventStreamService
    from .integration_service import IntegrationService
    from .logging_service import LoggingService
    from .runtime_query_service import RuntimeQueryService
    from .scheduler_service import SchedulerService
    from .state_proxy import StateProxy
    from .sync_executor_service import SyncExecutorService
    from .websocket.service import WebsocketService


class HassetteAccessorsMixin:
    """Typed accessors for the services and runtime state ``Hassette`` builds.

    ``Hassette.__init__`` builds every service, so each slot is set from construction on; this mixin only reads
    them.
    """

    config: "HassetteConfig"
    _loop: "asyncio.AbstractEventLoop | None"
    _loop_thread_id: int | None
    _session_manager: "SessionManager"
    _event_stream_service: "EventStreamService"
    _sync_executor_service: "SyncExecutorService"
    _command_executor: "CommandExecutor"
    _logging_service: "LoggingService"
    _database_service: "DatabaseService"
    _integration_service: "IntegrationService"
    _api_write_recorder: "ApiWriteRecorder"
    _runtime_query_service: "RuntimeQueryService"
    _telemetry_query_service: "TelemetryQueryService"
    _app_handler: "AppHandler"
    _app_bootstrap_coordinator: "AppBootstrapCoordinator"
    _websocket_service: "WebsocketService"
    _bus_service: "BusService"
    _bus: "Bus"
    _state_proxy: "StateProxy"
    _api_service: "ApiResource"
    _scheduler_service: "SchedulerService"
    _api: "Api"
    _states: "StateManager"
    _state_registry: "StateRegistry"
    _type_registry: "TypeRegistry"

    @property
    def session_id(self) -> int:
        """Return the current session ID.

        Raises:
            RuntimeError: If no session has been created.
        """
        return self.session_manager.session_id

    def try_session_id(self) -> int | None:
        """Return the current session ID, or None if no session exists yet."""
        try:
            return self.session_id
        except RuntimeError:
            return None

    @property
    def session_manager(self) -> "SessionManager":
        """SessionManager instance for session lifecycle management."""
        return self._session_manager

    @property
    def ws_url(self) -> str:
        """Construct the WebSocket URL for Home Assistant."""
        return build_ws_url(self.config)

    @property
    def rest_url(self) -> str:
        """Construct the REST API URL for Home Assistant."""
        return build_rest_url(self.config)

    @property
    def event_streams_closed(self) -> bool:
        """Whether the event streams were opened and have since closed.

        False while they are unopened (the root hasn't run).
        """
        return self._event_stream_service.channel_state is ChannelState.CLOSED

    @property
    def event_stream_service(self) -> "EventStreamService":
        """EventStreamService instance for internal event stream lifecycle."""
        return self._event_stream_service

    @property
    def loop(self) -> "asyncio.AbstractEventLoop":
        """Get the current event loop."""
        if self._loop is None:
            raise RuntimeError("Event loop is not running")
        return self._loop

    @property
    def loop_thread_id(self) -> int | None:
        """Thread id of the event-loop thread, or None before ``bind_loop()`` records it.

        None is a valid return, not an error. Callers that compare a thread ident against
        this value treat None as "the loop thread is not running yet".
        """
        return self._loop_thread_id

    @property
    def sync_executor_service(self) -> "SyncExecutorService":
        """The SyncExecutorService instance that owns the dedicated sync thread pool."""
        return self._sync_executor_service

    @property
    def command_executor(self) -> "CommandExecutor":
        """CommandExecutor for telemetry recording."""
        return self._command_executor

    def get_drop_counters(self) -> tuple[int, int, int]:
        """Return the command executor's telemetry drop counters.

        Returns:
            ``(dropped_overflow, dropped_exhausted, dropped_shutdown)``, as reported by
            ``CommandExecutor.get_drop_counters()``.
        """
        return self.command_executor.get_drop_counters()

    def get_error_handler_failures(self) -> int:
        """Return how many user error handler invocations raised or timed out this session.

        Returns:
            The count reported by ``CommandExecutor.get_error_handler_failures()``.
        """
        return self.command_executor.get_error_handler_failures()

    def get_log_queue_drops(self) -> int:
        """Return the number of log records dropped because the log queue was full.

        Drops here mean ``logging.log_queue_max`` is too small for the current log volume.
        These records reached no handler at all, so they are missing from console output as
        well as the database.

        Returns:
            Cumulative count of dropped log records since process start.
        """
        return self._logging_service.log_queue_drops

    def get_db_write_queue_drops(self) -> int:
        """Return the number of log records dropped because the DB write queue was full.

        Drops here mean ``database.write_queue_max`` is too small, or the persistence handler's
        queue was unavailable or closed. The records reached the persistence handler but were never
        written.

        Returns:
            Cumulative count of dropped log records since process start.
        """
        return self._logging_service.db_write_queue_drops

    def is_log_persistence_active(self) -> bool:
        """Return whether log records are currently being persisted to the database.

        False before the logging service starts, when its persistence handler failed to
        be created, and after the logging pipeline has shut down.
        """
        return self._logging_service.persistence_active

    @property
    def integration_service(self) -> "IntegrationService":
        """IntegrationService instance holding every app instance's declared entities and their state."""
        return self._integration_service

    @property
    def database_service(self) -> "DatabaseService":
        """DatabaseService instance for SQLite telemetry storage."""
        return self._database_service

    @property
    def api_write_recorder(self) -> "ApiWriteRecorder":
        """ApiWriteRecorder instance that records app-owned ``Api`` writes."""
        return self._api_write_recorder

    @property
    def logging_service(self) -> "LoggingService":
        """LoggingService instance for the async logging pipeline."""
        return self._logging_service

    @property
    def runtime_query_service(self) -> "RuntimeQueryService":
        """RuntimeQueryService instance for live in-memory state queries."""
        return self._runtime_query_service

    @property
    def telemetry_query_service(self) -> "TelemetryQueryService":
        """TelemetryQueryService instance for historical DB-backed telemetry queries."""
        return self._telemetry_query_service

    @property
    def app_handler(self) -> "AppHandler":
        """AppHandler instance for app lifecycle management."""
        return self._app_handler

    @property
    def app_bootstrap_coordinator(self) -> "AppBootstrapCoordinator":
        """AppBootstrapCoordinator instance for app-bootstrap release control."""
        return self._app_bootstrap_coordinator

    @property
    def websocket_service(self) -> "WebsocketService":
        """WebsocketService instance for HA WebSocket connection."""
        return self._websocket_service

    @property
    def bus_service(self) -> "BusService":
        """BusService instance for event bus management."""
        return self._bus_service

    @property
    def bus(self) -> "Bus":
        """Bus instance for internal event pub/sub."""
        return self._bus

    @property
    def state_proxy(self) -> "StateProxy":
        """StateProxy instance for entity state caching."""
        return self._state_proxy

    @property
    def api_service(self) -> "ApiResource":
        """ApiResource instance for HA REST/WebSocket transport."""
        return self._api_service

    @property
    def scheduler_service(self) -> "SchedulerService":
        """SchedulerService instance for job scheduling."""
        return self._scheduler_service

    @property
    def api(self) -> "Api":
        """The Home Assistant ``Api`` facade (REST and WebSocket calls)."""
        return self._api

    @property
    def states(self) -> "StateManager":
        """States manager instance for accessing Home Assistant states."""
        return self._states

    @property
    def state_registry(self) -> "StateRegistry":
        """State registry for managing state class registrations and conversions."""
        return self._state_registry

    @property
    def type_registry(self) -> "TypeRegistry":
        """Type registry for managing state value type conversions."""
        return self._type_registry
