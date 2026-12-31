"""Hassette's parts: what each one does, which services it runs, and the words the web UI has for it.

The API names each by its ``hassette_wire.HassettePart`` value. Everything else about them is here, and the web UI
gets a generated copy (``frontend/src/utils/hassette-parts.generated.ts``).

To add a part, add it to ``HassettePart`` and an entry to ``PARTS``. To add a service, add its class name to its
part's ``PartServices.names``. ``tests/unit/test_parts.py`` fails when either is missing. After any change, run
``python scripts/export_schemas.py --types``.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from hassette_wire import HassettePart

SERVICE_IF_BROKEN: Mapping[str, str] = {
    "FileWatcherService": "Editing an app won't reload it until Hassette restarts.",
}
"""Replaces a part's ``if_broken`` for a service whose failure has a narrower effect."""


@dataclass(frozen=True)
class PartServices:
    """The services a part runs, and what the Diagnostics page says about them."""

    names: tuple[str, ...]
    """Class names. Every direct child of ``Hassette`` is in one part's."""

    does: str
    """What the part does, shown while nothing is wrong with it."""

    if_broken: str
    """What a failed service in the part means for apps."""


@dataclass(frozen=True)
class Part:
    """What one part holds. Each page lists only the parts that have something for it."""

    name: str
    """What the pages call it."""

    services: PartServices | None = None
    """None for a part with no service of its own, which Diagnostics leaves out."""

    settings_about: str | None = None
    """What the part's settings decide, said on the Config page. None for a part with no settings."""

    counts_note: str | None = None
    """What the Diagnostics page says above the part's counts, when their names need it."""


PARTS: Mapping[HassettePart, Part] = {
    HassettePart.HOME_ASSISTANT: Part(
        name="Home Assistant",
        services=PartServices(
            names=("WebsocketService", "ApiResource", "StateProxy", "StateManager", "Api"),
            does="Keeps the connection to Home Assistant, and the entity states.",
            if_broken="Handlers may not see changes, and calls to Home Assistant may fail.",
        ),
        settings_about="How Hassette connects to Home Assistant.",
    ),
    HassettePart.EVENTS: Part(
        name="Events and handlers",
        services=PartServices(
            names=("EventStreamService", "BusService", "Bus", "CommandExecutor", "SyncExecutorService"),
            does="Passes events to the handlers that match, and runs them.",
            if_broken="Handlers may not run.",
        ),
        settings_about="How handlers run, and which events are ignored.",
    ),
    HassettePart.SCHEDULER: Part(
        name="Scheduler",
        services=PartServices(
            names=("SchedulerService", "Scheduler"),
            does="Starts jobs when they're due.",
            if_broken="Scheduled jobs may not run.",
        ),
        settings_about="How long a job can run, and when it counts as late.",
    ),
    HassettePart.APPS: Part(
        name="App loading",
        services=PartServices(
            names=("AppHandler", "AppBootstrapCoordinator", "FileWatcherService"),
            does="Starts apps, and reloads them when a file changes.",
            if_broken="Apps may not start or reload.",
        ),
        settings_about="Where apps are, and when they reload.",
    ),
    HassettePart.HISTORY: Part(
        name="History",
        services=PartServices(
            names=("DatabaseService", "SessionManager", "DatabaseQueryService"),
            does="Saves runs, calls and restarts.",
            if_broken="Runs and calls may not be saved.",
        ),
        settings_about="How long runs and calls are kept.",
        counts_note="Records that couldn't be saved. What they describe still happened.",
    ),
    HassettePart.LOGS: Part(
        name="Logs",
        services=PartServices(
            names=("LoggingService",),
            does="Saves log lines.",
            if_broken="Log lines may not be saved.",
        ),
        settings_about="How much is logged, and for how long it's kept.",
    ),
    HassettePart.INTEGRATION: Part(
        name="Integration",
        services=PartServices(
            names=("IntegrationService",),
            does="Shows the entities your apps create in Home Assistant.",
            if_broken="The entities your apps create may not update in Home Assistant.",
        ),
    ),
    HassettePart.WEB: Part(
        name="Web UI and API",
        services=PartServices(
            names=("WebApiService", "RuntimeQueryService"),
            does="Serves this site and the command line.",
            if_broken="Parts of this site or the command line may not work.",
        ),
        settings_about="How this site is served, and who can open it.",
    ),
    HassettePart.CLI: Part(name="Command line", settings_about="How the hassette command reaches Hassette."),
    HassettePart.HASSETTE: Part(
        name="Hassette itself", settings_about="Its folders, timezone, and how it starts and stops."
    ),
}
"""Every part, in the order the pages list them."""

SERVICE_PARTS: Mapping[str, HassettePart] = {
    service: key for key, part in PARTS.items() if part.services is not None for service in part.services.names
}
"""The part each of Hassette's own services belongs to, by class name. Derived from ``PARTS``."""
