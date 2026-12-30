"""Shared mock hassette factory for unit and integration tests.

Provides :func:`make_mock_hassette` (internal test-suite helper) and
:func:`make_ws_hassette_stub` (internal WebSocket test preset).
"""

import asyncio
import atexit
import logging
import shutil
import tempfile
import threading
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, seal

from hassette.clock import Clock
from hassette.core.pipeline_counters import PipelineCounters
from hassette.logging_ import LogIdentity
from hassette.resources.failure_report import deliver_failure
from hassette.testing.config import TEST_WS_URL, make_test_config


def make_mock_hassette(
    *,
    data_dir: Path | str | None = None,
    set_ready: bool = True,
    set_loop: bool = True,
    sealed: bool = True,
    **config_overrides: Any,
) -> AsyncMock:
    """Create a fully-wired :class:`unittest.mock.AsyncMock` that stands in for Hassette.

    The mock combines a real, Pydantic-validated :class:`~hassette.config.config.HassetteConfig`
    (via :func:`~hassette.testing.config.make_test_config`) with ``AsyncMock`` shells for all
    non-configuration attributes. This eliminates config drift across test files while keeping
    unit tests lightweight — no real Hassette ``__init__`` side effects.

    After wiring all standard attributes, :func:`unittest.mock.seal` is applied so that
    accessing any attribute not explicitly set here raises ``AttributeError``. Tests that need
    additional attributes beyond the defaults pass ``sealed=False``, set their extras, and
    optionally seal the mock themselves.

    Args:
        data_dir: Directory for Hassette data. Defaults to ``tempfile.mkdtemp()`` so unit
            tests don't need ``tmp_path``. Integration tests that need DB isolation should
            pass ``tmp_path`` or ``tmp_path_factory.mktemp()``.
        set_ready: If ``True`` (default), calls ``hassette.ready_event.set()`` so the mock
            appears ready immediately.
        set_loop: If ``True`` (default), sets ``hassette.loop`` to the running event loop via
            ``asyncio.get_running_loop()``. Pass ``False`` for session-scoped or synchronous
            fixtures that run outside an async event loop.
        sealed: If ``True`` (default), calls :func:`unittest.mock.seal` after wiring all
            attributes. Pass ``False`` if the test needs to set additional attributes.
        **config_overrides: Any :class:`~hassette.config.config.HassetteConfig` field to
            override. Merged on top of ``make_test_config()`` defaults. Nested group fields
            may be passed as dicts::

                make_mock_hassette(database={"retention_days": 60})

    Returns:
        A sealed (by default) :class:`~unittest.mock.AsyncMock` with:

        - ``.config``: real :class:`~hassette.config.config.HassetteConfig` instance
        - ``.clock``: a real wall-time :class:`~hassette.clock.Clock` in ``config.timezone``
        - ``.ready_event``, ``.shutdown_event``: :class:`asyncio.Event` instances
        - ``.report_service_failure``: :class:`~unittest.mock.Mock`, a synchronous no-op
        - ``.report_failure``: :class:`~unittest.mock.Mock` wrapping the real failure channel
          (logs once through the owner's lifecycle logger); ``.failure_sink`` is ``None``
        - ``.lifecycle_logger``: the ``hassette`` logger, and ``.unique_name``: ``"Hassette"``, which the failure
          channel reads when the root is the owner
        - ``.event_streams_closed``: ``False``
        - ``.loop_thread_id``: current thread ident
        - ``.loop``: running event loop (or ``None`` if ``set_loop=False``)
        - ``.scheduler_service``: an :class:`~unittest.mock.AsyncMock` child whose synchronous registration and
          removal methods (``build_registration``, ``add_job``, ``remove_job``, ``remove_jobs``,
          ``remove_for_replace``, ``mark_job_removed``) are :class:`~unittest.mock.Mock`
        - ``.bus_service.build_registration``, ``.add_listener``, ``.remove_listener``,
          ``.mark_listener_cancelled``: :class:`~unittest.mock.Mock`
        - ``.bus_service.remove_listeners_by_owner``: :class:`~unittest.mock.Mock`
        - ``.bus_service.get_listeners_by_owner``: :class:`~unittest.mock.Mock` returning ``[]``
        - ``.integration_service.release``, ``.claim``: :class:`~unittest.mock.Mock`;
          ``.entities``: :class:`~unittest.mock.Mock` returning ``[]`` (nothing committed)
        - ``.app_handler.get``: :class:`~unittest.mock.Mock` returning ``None`` (no app running)
        - ``.app_handler.registry.app_keys``, ``.flagged_app_keys``, ``.all_apps``: :class:`~unittest.mock.Mock`
          returning ``[]`` (no app running or flagged)
        - ``.app_bootstrap_coordinator.is_released``: :class:`~unittest.mock.Mock` returning ``True``
        - ``.app_bootstrap_coordinator.wait_released``: :class:`~unittest.mock.AsyncMock` returning
            ``True``
        - ``.runtime_query_service``: :class:`~unittest.mock.Mock` (its ``publish_*`` broadcasts are synchronous)
        - ``.session_id``: ``None``
        - ``.session_manager``: :class:`~unittest.mock.Mock`, so a lifecycle row is recorded, not written; set a real
            ``SessionManager`` to write
        - ``.database_service``: :class:`~unittest.mock.Mock` (the restart path enqueues a retire step on it)
        - ``.pipeline_counters``: a real :class:`~hassette.core.pipeline_counters.PipelineCounters`
        - ``.wait_for_ready``: :class:`~unittest.mock.AsyncMock` returning ``True``
        - ``.children``: ``[]``
        - ``._sync_executor_service`` / ``.sync_executor_service``: ``None`` (not wired;
            tests needing ``run_in_thread`` must inject a real ``SyncExecutorService``
            into both attributes)
        - ``.sync_executor``: ``None`` (not wired; tests needing ``run_in_thread``
            must inject a real ``SyncExecutor``)

    Example::

        async def test_something():
            hassette = make_mock_hassette()
            assert hassette.config.token.get_secret_value() == "test-token"
    """
    if data_dir is None:
        data_dir = tempfile.mkdtemp()
        atexit.register(shutil.rmtree, data_dir, True)

    config = make_test_config(data_dir=data_dir, **config_overrides)

    hassette = AsyncMock()
    hassette.config = config
    hassette.clock = Clock(config.timezone)

    # Readiness / shutdown signals
    ready_event = asyncio.Event()
    if set_ready:
        ready_event.set()
    hassette.ready_event = ready_event
    hassette.shutdown_event = asyncio.Event()

    # Fatal-exit state — matches a real fresh Hassette (no fatal reason recorded yet). Explicit so
    # code that branches on `fatal_shutdown_reason is not None` does not see MagicMock's auto-truthy
    # attribute (e.g. finalize_session persisting a spurious failure status). Set both the property
    # name (read path) and the backing field.
    hassette._fatal_shutdown_reason = None
    hassette.fatal_shutdown_reason = None

    # Service failure reports — a synchronous no-op, like the harness's. Sealed, an unconfigured
    # attribute raises; unsealed, AsyncMock would return an unawaited coroutine.
    hassette.report_service_failure = Mock(return_value=None)
    hassette.record_service_status = Mock(return_value=None)
    # The real failure channel, so sites still log their one ERROR; a Mock so tests can assert on reports.
    hassette.failure_sink = None
    hassette.report_failure = Mock(side_effect=partial(deliver_failure, hassette))

    # Event stream state
    hassette.event_streams_closed = False

    # Thread / loop identity — TaskBucket.spawn reads the public loop_thread_id accessor.
    hassette.loop_thread_id = threading.get_ident()
    if set_loop:
        try:
            hassette.loop = asyncio.get_running_loop()
        except RuntimeError:
            hassette.loop = None
    else:
        hassette.loop = None

    # Scheduler service — production reads the public scheduler_service accessor. Registration and removal are
    # synchronous, so those members are plain Mocks; an AsyncMock child would hand back never-awaited coroutines.
    for name in (
        "build_registration",
        "add_job",
        "remove_job",
        "remove_jobs",
        "remove_for_replace",
        "mark_job_removed",
    ):
        setattr(hassette.scheduler_service, name, Mock())

    # Bus service stubs — production reads the public bus_service accessor.
    hassette.bus_service.remove_listeners_by_owner = Mock()
    hassette.bus_service.get_listeners_by_owner = Mock(return_value=[])
    for name in ("build_registration", "add_listener", "remove_listener", "mark_listener_cancelled"):
        setattr(hassette.bus_service, name, Mock())

    # Integration service stubs — an app's Integration child reads these synchronously at commit and shutdown.
    hassette.integration_service.release = Mock()
    hassette.integration_service.claim = Mock()
    hassette.integration_service.entities = Mock(return_value=[])

    # App handler stubs — get() is synchronous; return None (no app running by default)
    hassette.app_handler.get = Mock(return_value=None)
    hassette.app_handler.registry.app_keys = Mock(return_value=[])
    hassette.app_handler.registry.flagged_app_keys = Mock(return_value=[])
    hassette.app_handler.registry.all_apps = Mock(return_value=[])

    # App bootstrap coordinator stubs — released by default so lifecycle admission passes.
    hassette.app_bootstrap_coordinator.is_released = Mock(return_value=True)
    hassette.app_bootstrap_coordinator.wait_released = AsyncMock(return_value=True)

    # Runtime query service — its broadcasts are synchronous; a Mock records them without an unawaited coroutine.
    # Its methods are created before seal() so a sealed mock records the calls instead of raising AttributeError.
    hassette.runtime_query_service = Mock()
    hassette.runtime_query_service.publish_app_status = Mock(return_value=None)
    hassette.runtime_query_service.publish_entity_state = Mock(return_value=None)
    hassette.runtime_query_service.put_to_clients = Mock(return_value=None)

    # Database / session (wired by initialized_db after DB setup)
    hassette.session_id = None
    hassette.try_session_id = Mock(return_value=None)
    hassette.session_manager = Mock()
    hassette.session_manager.write_lifecycle_row = Mock(return_value=None)
    hassette.database_service = Mock()

    # Telemetry drop counters — real, so counting code (synchronous) never leaves an unawaited AsyncMock call.
    hassette.pipeline_counters = PipelineCounters()

    # Async utilities
    hassette.wait_for_ready = AsyncMock(return_value=True)

    # Resource children
    hassette.children = []

    # Child resources derive their logger name from the parent's (Resource._get_logger_name).
    hassette._get_logger_name = Mock(return_value="hassette")
    # ...and their log identity from the parent's (Resource.owner_log_identity); Hassette owns no app.
    hassette.owner_log_identity = Mock(side_effect=lambda author: LogIdentity(author=author))
    # ...and their framework_log_level override from the parent's (Resource.owner_framework_log_level).
    hassette.owner_framework_log_level = Mock(return_value=None)

    # SyncExecutorService — set both the backing field and the public accessor (same
    # pattern as fatal_shutdown_reason above) so tests that reference
    # `hassette.sync_executor_service`/`hassette._sync_executor_service` directly don't
    # raise AttributeError on sealed mocks. `_create_task_bucket` itself only reads
    # `hassette.sync_executor` (the capability class, wired below) — never this attribute.
    hassette._sync_executor_service = None
    hassette.sync_executor_service = None

    # SyncExecutor — the plain capability class (not the Service wrapper above).
    # _create_task_bucket reads `hassette.sync_executor` unconditionally, so sealed
    # mocks need it stubbed or every TaskBucket construction raises AttributeError.
    hassette.sync_executor = None

    # Root ownership (bucket_owner of a parentless bucket) makes deliver_failure read these from the root.
    hassette.lifecycle_logger = logging.getLogger("hassette")
    hassette.unique_name = "Hassette"

    if sealed:
        seal(hassette)

    return hassette


def make_ws_hassette_stub(*, sealed: bool = True) -> AsyncMock:
    """Create a mock hassette pre-configured for WebSocket testing with fast timeouts.

    Thin wrapper around :func:`make_mock_hassette` that bakes in the config overrides
    needed by ``test_ws_connection_state.py`` and ``test_websocket_readiness_events.py``.
    Both test files share an identical config shape — this wrapper eliminates duplication.

    The ``websocket.*`` overrides use low-single-digit connection and heartbeat values so tests
    complete quickly. The non-websocket overrides set DEBUG logging and lifecycle timeouts.

    Args:
        sealed: If ``True`` (default), calls :func:`unittest.mock.seal` after wiring all
            attributes. Pass ``False`` if the test needs to set additional attributes
            (e.g. ``send_event``) after construction.

    Returns:
        A :class:`~unittest.mock.AsyncMock` configured for WebSocket unit tests.
    """
    hassette = make_mock_hassette(
        sealed=False,
        logging={"log_level": "DEBUG", "websocket": "DEBUG", "task_bucket": "DEBUG"},
        lifecycle={"shutdown_timeout_seconds": 10, "task_cancellation_timeout_seconds": 5},
        verify_ssl=False,
        websocket={
            "connection_timeout_seconds": 5,
            "heartbeat_interval_seconds": 5,
        },
    )
    hassette.ws_url = TEST_WS_URL
    if sealed:
        seal(hassette)
    return hassette
