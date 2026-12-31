"""Reusable factories for web/API test stubs (Hassette, RuntimeQueryService, FastAPI app).

These build MagicMock-based stubs for testing HTTP endpoints, HTML responses,
and WebSocket frames — as opposed to ``HassetteHarness`` which wires real
components for integration tests (bus routing, scheduler, state propagation).
"""

import asyncio
import ipaddress
import threading
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from hassette_wire import (
    AppStatus,
    BlockingFindingsResponse,
    ResourceStatus,
    SettingSource,
    UnattributedBlockingResponse,
)
from whenever import Instant

from hassette.config.models import DEFAULT_WEB_API_PORT, BlockingIODetectionConfig, LoggingConfig
from hassette.core.runtime_query_service import RuntimeQueryService
from hassette.core.state_proxy_sync import StateCacheFreshness
from hassette.integration.declarations import CommandDispatchResult, CommittedEntity, IntegrationPlatform
from hassette.pipeline_counters import PipelineCounters
from hassette.schemas.app_outcomes import AppReload, InstanceOutcome, OutcomeResult
from hassette.schemas.app_snapshots import AppManifestInfo, AppStatusSnapshot
from hassette.schemas.summary_models import AppHealthAggregates
from hassette.testing._ws_mocks import configure_ready_websocket_mock
from hassette.web.auth.trusted_proxies import TrustedProxySet
from tests.support.state_proxy_mocks import configure_state_proxy_mock
from tests.support.task_buckets import make_closing_task_bucket
from tests.support.web_manifest_helpers import STUB_BOOT_ID, STUB_STATUS_REVISION, make_full_snapshot

STUB_START_EPOCH = 1704067200.0
"""2024-01-01T00:00:00Z, the reference time stubs and e2e fixtures share."""
STUB_BASE_URL = "http://127.0.0.1:8123"
STUB_DATA_DIR = "/srv/hassette/data"
STUB_CONFIG_DIR = "/srv/hassette/config"
STUB_HOST = "0.0.0.0"
STUB_STARTUP_TIMEOUT = 30
STUB_APP_STARTUP_TIMEOUT = 20
STUB_SHUTDOWN_TIMEOUT = 10
STUB_APPS_DIR = "/srv/hassette/apps"
STUB_BEHIND_SCHEDULE_THRESHOLD = 5
STUB_CORS_ORIGINS = ("http://localhost:3000",)
STUB_RETENTION_DAYS = 7

LOOPBACK = "127.0.0.1"
"""The peer address ``ASGITransport`` reports and a local uvicorn server sees."""


def trusted_proxy_set(*addresses: str) -> TrustedProxySet:
    """A resolved ``trusted_proxies`` set matching exactly these IP or CIDR literals (no hostnames)."""
    return TrustedProxySet(
        literal_networks=frozenset(ipaddress.ip_network(a) for a in addresses), hostname_entries=MappingProxyType({})
    )


def wire_telemetry_stubs(hassette: MagicMock) -> None:
    """Wire empty-return async stubs for all TelemetryQueryService methods."""
    ts = hassette._telemetry_query_service
    ts.get_listener_summary = AsyncMock(return_value=[])
    ts.get_job_summary = AsyncMock(return_value=[])
    ts.get_app_health_aggregates = AsyncMock(return_value=AppHealthAggregates.empty())
    ts.get_all_app_summaries = AsyncMock(return_value={})
    ts.get_executions = AsyncMock(return_value=[])
    ts.get_listener_misses = AsyncMock(return_value=[])
    ts.get_counter_slices = AsyncMock(return_value=[])
    ts.get_execution_by_id = AsyncMock(return_value=None)
    ts.get_slow_handlers = AsyncMock(return_value=[])
    ts.check_health = AsyncMock(return_value=None)
    ts.get_per_app_activity_buckets = AsyncMock(return_value={})
    ts.get_per_app_last_errors = AsyncMock(return_value={})
    ts.get_per_app_newest_runs = AsyncMock(return_value={})
    ts.get_per_app_last_actions = AsyncMock(return_value={})
    ts.get_per_app_refused_calls = AsyncMock(return_value={})
    ts.get_blocking_event_counts = AsyncMock(return_value={})
    ts.get_blocking_findings = AsyncMock(return_value=BlockingFindingsResponse(findings=[]))
    ts.get_unattributed_blocking = AsyncMock(return_value=UnattributedBlockingResponse(recent=[]))
    ts.get_restarts = AsyncMock(return_value=[])
    ts.get_connection_outages = AsyncMock(return_value=[])
    ts.get_service_failures = AsyncMock(return_value=[])
    ts.get_freezes = AsyncMock(return_value=([], 0))
    ts.get_app_recent_activity = AsyncMock(return_value=[])
    ts.get_all_app_manifests = AsyncMock(return_value=[])
    ts.get_app_manifest = AsyncMock(return_value=None)
    ts.get_log_records = AsyncMock(return_value=[])
    ts.get_log_page = AsyncMock(return_value=([], None, 0))
    ts.get_log_counts = AsyncMock(return_value=([], 0))
    ts.get_log_records_by_execution = AsyncMock(return_value=([], False))
    ts.get_api_writes_by_execution = AsyncMock(return_value=([], False))
    ts.check_execution_predates_retention_cutoff = AsyncMock(return_value=False)
    hassette.telemetry_query_service = ts


def wire_root_fields(hassette: MagicMock) -> None:
    """Pin root-level Hassette attributes that MagicMock would otherwise auto-create as truthy mocks."""
    # Matches a real fresh Hassette (no fatal reason yet) so code branching on
    # `fatal_shutdown_reason is not None` sees None, not MagicMock's auto-truthy attribute.
    hassette._fatal_shutdown_reason = None
    hassette.fatal_shutdown_reason = None

    # Thread / loop identity — matches make_mock_hassette()/HassetteHarness so any code that
    # reaches the real lifecycle.start()/cancel() path through this stub takes the same-thread
    # fast path instead of silently no-op'ing through a MagicMock .loop.call_soon_threadsafe().
    hassette.loop_thread_id = threading.get_ident()

    hassette.pipeline_counters = PipelineCounters()
    hassette.is_log_persistence_active.return_value = True

    hassette.children = []

    # Service failure reports are synchronous; a no-op like the harness's.
    hassette.report_service_failure = MagicMock(return_value=None)
    hassette.record_service_status = MagicMock(return_value=None)


def wire_config(
    hassette: MagicMock,
    *,
    run_web_api: bool,
    run_web_ui: bool,
    cors_origins: tuple[str, ...],
    auth_enabled: bool,
    log_level: str,
    dev_mode: bool,
    allow_reload_in_prod: bool,
) -> None:
    """Set ``hassette.config`` attributes and a matching ``model_dump()`` return value."""
    config = hassette.config
    config.state.pending = {}
    config.state.rejected = None
    config.state.setting_sources.return_value = {}
    config.state.unread_files.return_value = {}
    config.state.loaded_at = Instant.now()
    config.state.source_of.return_value = SettingSource(kind="default")
    # Root-level fields
    config.dev_mode = dev_mode
    config.base_url = STUB_BASE_URL
    config.asyncio_debug_mode = False
    config.allow_reload_in_prod = allow_reload_in_prod
    config.data_dir = STUB_DATA_DIR
    config.config_dir = STUB_CONFIG_DIR
    # web_api group
    config.web_api.run = run_web_api
    config.web_api.run_ui = run_web_ui
    config.web_api.ui_hot_reload = False
    config.web_api.host = STUB_HOST
    config.web_api.port = DEFAULT_WEB_API_PORT
    config.web_api.cors_origins = cors_origins
    config.web_api.auth_enabled = auth_enabled
    # logging group
    config.logging = LoggingConfig.model_validate({"log_level": log_level})
    config.blocking_io = BlockingIODetectionConfig()
    # lifecycle group
    config.lifecycle.startup_timeout_seconds = STUB_STARTUP_TIMEOUT
    config.lifecycle.app_startup_timeout_seconds = STUB_APP_STARTUP_TIMEOUT
    config.lifecycle.shutdown_timeout_seconds = STUB_SHUTDOWN_TIMEOUT
    # app group
    config.apps.warn_unconfigured = True
    config.apps.directory = STUB_APPS_DIR
    # scheduler group
    config.scheduler.behind_schedule_threshold_seconds = STUB_BEHIND_SCHEDULE_THRESHOLD
    # file_watcher group
    config.file_watcher.watch_files = True

    # model_dump return value — mirrors the attribute assignments above so the config
    # endpoint (which calls hassette.config.model_dump(mode="json")) receives a real dict
    # rather than a MagicMock.  Per-test attribute overrides on hassette.config.* won't
    # automatically reflect here; tests that need specific serialised values should update
    # model_dump.return_value directly or use a real HassetteConfig fixture.
    config.model_dump.return_value = {
        "dev_mode": dev_mode,
        "base_url": STUB_BASE_URL,
        "asyncio_debug_mode": False,
        "allow_reload_in_prod": allow_reload_in_prod,
        "token": None,
        "data_dir": STUB_DATA_DIR,
        "config_dir": STUB_CONFIG_DIR,
        "web_api": {
            "run": run_web_api,
            "run_ui": run_web_ui,
            "ui_hot_reload": False,
            "host": STUB_HOST,
            "port": DEFAULT_WEB_API_PORT,
            "cors_origins": list(cors_origins),
            "auth_enabled": auth_enabled,
        },
        "logging": {"log_level": log_level, "web_api": log_level},
        "lifecycle": {
            "startup_timeout_seconds": STUB_STARTUP_TIMEOUT,
            "app_startup_timeout_seconds": STUB_APP_STARTUP_TIMEOUT,
            "shutdown_timeout_seconds": STUB_SHUTDOWN_TIMEOUT,
        },
        "apps": {"warn_unconfigured": True, "directory": STUB_APPS_DIR},
        "scheduler": {"behind_schedule_threshold_seconds": STUB_BEHIND_SCHEDULE_THRESHOLD},
        "file_watcher": {"watch_files": True},
        "database": {"retention_days": STUB_RETENTION_DAYS},
        "websocket": {},
        "blocking_io": {},
    }


def wire_state_proxy(
    hassette: MagicMock,
    *,
    states: dict[str, dict[str, Any]] | None,
    is_ready: bool,
    has_state_capability: bool,
    cache_freshness: StateCacheFreshness | None,
) -> None:
    """Alias ``state_proxy`` and make its lookups read the stubbed ``states`` dict."""
    proxy = hassette._state_proxy
    hassette.state_proxy = proxy
    configure_state_proxy_mock(
        proxy,
        states=states,
        is_ready=is_ready,
        has_state_capability=has_state_capability,
        cache_freshness=cache_freshness,
    )
    proxy.get_state.side_effect = lambda eid: proxy.states.get(eid)
    proxy.get_domain_states.side_effect = lambda domain: {
        eid: s for eid, s in proxy.states.items() if eid.startswith(f"{domain}.")
    }


def wire_websocket(hassette: MagicMock, *, connected: bool) -> None:
    """Alias ``websocket_service`` as a running service, connected or never-connected."""
    ws = hassette._websocket_service
    hassette.websocket_service = ws
    ws._status = ResourceStatus.RUNNING
    if connected:
        configure_ready_websocket_mock(ws)
        return
    ws._connected_event = asyncio.Event()
    ws._send_ready_event = asyncio.Event()
    ws.is_connected = False
    ws.has_ever_connected = False
    ws.get_connected_generation.return_value = None
    ws.wait_connected = AsyncMock(return_value=False)
    ws.wait_connected_generation = AsyncMock(return_value=None)


def wire_bootstrap_coordinator(hassette: MagicMock, *, released: bool) -> None:
    """Alias ``app_bootstrap_coordinator`` with its release latch fixed to ``released``."""
    coordinator = hassette._app_bootstrap_coordinator
    hassette.app_bootstrap_coordinator = coordinator
    coordinator.is_released = MagicMock(return_value=released)
    coordinator.wait_released = AsyncMock(return_value=released)


def wire_app_handler(
    hassette: MagicMock,
    *,
    manifests: list[AppManifestInfo] | None,
    old_snapshot: AppStatusSnapshot | None,
    app_action_mocks: bool,
) -> None:
    """Alias ``app_handler`` and give its registry real containers instead of truthy mocks."""
    handler = hassette._app_handler
    hassette.app_handler = handler
    registry = handler.registry

    # New-style manifest snapshot
    registry.get_full_snapshot.return_value = make_full_snapshot(manifests)

    # overlay_runtime_state() reads `.manifests` (dict) and `.only_apps` (frozenset) directly
    # off the registry -- a bare MagicMock attribute would return a truthy MagicMock instead
    # of a real empty container, breaking the "DB-only app" branch. Tests that need a
    # "currently configured" overlay result should replace `registry` with a real AppRegistry.
    registry.manifests = {}
    registry.only_apps = frozenset()
    # The DB-only branch also asks the registry for needs-restart records; no app has one here.
    registry.build_orphaned_flag_info = MagicMock(return_value=None)
    # With no manifest and no flagged instance, every app rolls up STOPPED, read at a fixed revision.
    registry.app_status = MagicMock(return_value=AppStatus.STOPPED)
    registry.status_revision = STUB_STATUS_REVISION

    # App status snapshot (AppStatusSnapshot domain object)
    handler.get_status_snapshot.return_value = old_snapshot if old_snapshot is not None else AppStatusSnapshot()

    if app_action_mocks:
        # Each action reports one succeeded instance, so the route answers 200. Tests of the
        # 409/500 mapping set their own return value.
        succeeded = (InstanceOutcome(instance_name="instance_0", result=OutcomeResult.SUCCEEDED),)
        for name in ("start_app", "stop_app", "reload_app", "start_instance", "stop_instance", "reload_instance"):
            setattr(handler, name, AsyncMock(return_value=succeeded))
        for name in ("reload_all", "reload_changed"):
            setattr(handler, name, AsyncMock(return_value=(AppReload("my_app", "reload", succeeded),)))
        # The debug-capture toggle reports the requested state on the instance it targeted, or on instance_0.
        handler.set_debug_capture = MagicMock(
            side_effect=lambda _app_key, instance_name, enabled: {instance_name or "instance_0": enabled}
        )


def wire_bus_and_scheduler(hassette: MagicMock, *, scheduler_jobs: list[Any] | None) -> None:
    """Alias ``bus_service``/``scheduler_service`` with empty execution counts and the given jobs."""
    hassette.bus_service = hassette._bus_service
    hassette._bus_service.live_execution_counts = MagicMock(return_value={})
    hassette._bus_service.pending_wait_for_count = 0

    hassette.scheduler_service = hassette._scheduler_service
    hassette._scheduler_service.get_all_jobs = AsyncMock(return_value=scheduler_jobs or [])


def wire_integration_service(
    hassette: MagicMock, *, declared_entities: dict[tuple[str, str], list[CommittedEntity]] | None = None
) -> None:
    """Alias ``integration_service`` with the given committed entities per ``(app_key, instance_name)``.

    An instance in ``declared_entities`` counts as running, so ``dispatch_command`` dispatches a command to one
    of its keys on the right platform and answers ``NOT_DECLARED`` otherwise; every other instance answers
    ``NOT_RUNNING``, as an instance with no live owner does. ``boot_id`` and ``entity_revision`` are fixed.
    """
    entities = declared_entities or {}

    async def dispatch_command(
        app_key: str, instance_name: str, key: str, platform: IntegrationPlatform, _value: bool | None
    ) -> CommandDispatchResult:
        if (app_key, instance_name) not in entities:
            return CommandDispatchResult.NOT_RUNNING
        declared = {(e.declaration.key, e.declaration.platform) for e in entities[app_key, instance_name]}
        if (key, platform) not in declared:
            return CommandDispatchResult.NOT_DECLARED
        return CommandDispatchResult.DISPATCHED

    service = hassette.integration_service = hassette._integration_service
    service.entities = MagicMock(side_effect=lambda app_key, name: entities.get((app_key, name), []))
    service.boot_id = STUB_BOOT_ID
    service.entity_revision = 0
    service.dispatch_command = AsyncMock(side_effect=dispatch_command)


def wire_database(hassette: MagicMock) -> None:
    """Alias ``database_service``; ``submit()`` returns no rows."""
    hassette.database_service = hassette._database_service
    hassette._database_service.submit = AsyncMock(return_value=[])


def create_hassette_stub(
    *,
    # Config
    run_web_api: bool = True,
    run_web_ui: bool = True,
    cors_origins: tuple[str, ...] = STUB_CORS_ORIGINS,
    auth_enabled: bool = False,
    log_level: str = "INFO",
    dev_mode: bool = True,
    allow_reload_in_prod: bool = False,
    # State
    states: dict[str, dict[str, Any]] | None = None,
    is_ready: bool = True,
    has_state_capability: bool | None = None,
    cache_freshness: StateCacheFreshness | None = None,
    # Websocket / bootstrap
    websocket_connected: bool = True,
    bootstrap_released: bool | None = None,
    # Apps
    manifests: list[AppManifestInfo] | None = None,
    old_snapshot: AppStatusSnapshot | None = None,
    app_action_mocks: bool = False,
    # Scheduler — jobs returned by get_all_jobs(), i.e. the live registry (_jobs_by_id), not
    # just heap-resident jobs; include waiting/completed/manual jobs here to test enrichment.
    scheduler_jobs: list[Any] | None = None,
    # Integration — committed entities by (app_key, instance_name)
    declared_entities: dict[tuple[str, str], list[CommittedEntity]] | None = None,
) -> MagicMock:
    """Build a fully-wired MagicMock Hassette stub for web/API test fixtures.

    All ``hassette.<public> = hassette._<private>`` wiring, state proxy
    side effects, and snapshot plumbing is handled automatically.

    ``is_ready``, ``websocket_connected``, and ``bootstrap_released`` are three
    independent lifecycle signals in the real framework (see
    ``.claude/rules/core-startup.md``'s description of ``StateProxy``, ``WebsocketService``, and
    ``AppBootstrapCoordinator``) and are kept independent here:

    - ``is_ready`` controls only the mocked StateProxy's readiness.
    - ``websocket_connected`` controls only the mocked WebsocketService's
      connection state.
    - ``bootstrap_released`` controls only the mocked AppBootstrapCoordinator's
      release latch. Defaults to ``has_state_capability`` when not given
      explicitly, since a real coordinator only releases once initial state
      capability has been reached.
    """
    hassette = MagicMock()
    if has_state_capability is None:
        has_state_capability = True
    if bootstrap_released is None:
        bootstrap_released = has_state_capability

    wire_root_fields(hassette)
    wire_config(
        hassette,
        run_web_api=run_web_api,
        run_web_ui=run_web_ui,
        cors_origins=cors_origins,
        auth_enabled=auth_enabled,
        log_level=log_level,
        dev_mode=dev_mode,
        allow_reload_in_prod=allow_reload_in_prod,
    )
    wire_state_proxy(
        hassette,
        states=states,
        is_ready=is_ready,
        has_state_capability=has_state_capability,
        cache_freshness=cache_freshness,
    )
    wire_websocket(hassette, connected=websocket_connected)
    wire_bootstrap_coordinator(hassette, released=bootstrap_released)
    wire_app_handler(hassette, manifests=manifests, old_snapshot=old_snapshot, app_action_mocks=app_action_mocks)
    wire_bus_and_scheduler(hassette, scheduler_jobs=scheduler_jobs)
    wire_integration_service(hassette, declared_entities=declared_entities)
    hassette.runtime_query_service = hassette._runtime_query_service
    hassette.session_manager.started_at = None
    wire_database(hassette)
    wire_telemetry_stubs(hassette)
    return hassette


def create_mock_runtime_query_service(
    mock_hassette: MagicMock,
    *,
    start_time: float = STUB_START_EPOCH,
    use_real_lock: bool = True,
) -> RuntimeQueryService:
    """Build a RuntimeQueryService wired to the given mock Hassette.

    Args:
        mock_hassette: The mock Hassette instance to wire into.
        start_time: Epoch timestamp for uptime calculations.
        use_real_lock: If True, use ``asyncio.Lock()`` (requires a running
            event loop on Python 3.12+).  Set to False for session-scoped
            fixtures where no loop is active yet.
    """
    svc = RuntimeQueryService.__new__(RuntimeQueryService)
    svc.hassette = mock_hassette
    svc._ws_clients = set()
    svc._lock = asyncio.Lock() if use_real_lock else MagicMock()
    svc._start_time = start_time
    svc._subscriptions = []
    svc._pending_completions = []
    svc._flush_scheduled = False
    svc.task_bucket = make_closing_task_bucket()
    svc.logger = MagicMock()
    mock_hassette.runtime_query_service = svc
    return svc
