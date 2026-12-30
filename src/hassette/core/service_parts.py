"""Which part of Hassette each of its own services belongs to, by what it does.

``GET /api/health`` reports the part with each service, and the Diagnostics page groups them by it. Every direct
child of ``Hassette`` needs an entry: a unit test fails when one has none.
"""

from collections.abc import Mapping

from hassette_wire import HassettePart

_SERVICES_BY_PART: Mapping[HassettePart, tuple[str, ...]] = {
    HassettePart.HOME_ASSISTANT: ("WebsocketService", "ApiResource", "StateProxy", "StateManager", "Api"),
    HassettePart.EVENTS_AND_HANDLERS: (
        "EventStreamService",
        "BusService",
        "Bus",
        "CommandExecutor",
        "SyncExecutorService",
    ),
    HassettePart.SCHEDULER: ("SchedulerService", "Scheduler"),
    HassettePart.APP_LOADING: ("AppHandler", "AppBootstrapCoordinator", "FileWatcherService"),
    HassettePart.HISTORY: ("DatabaseService", "SessionManager", "TelemetryQueryService"),
    HassettePart.LOGS: ("LoggingService",),
    HassettePart.INTEGRATION: ("IntegrationService",),
    HassettePart.WEB_UI_AND_API: ("WebApiService", "RuntimeQueryService", "WebUiWatcherService"),
}

SERVICE_PARTS: Mapping[str, HassettePart] = {
    service: part for part, services in _SERVICES_BY_PART.items() for service in services
}
