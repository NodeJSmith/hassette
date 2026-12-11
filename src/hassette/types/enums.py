from enum import StrEnum, auto

from hassette_wire import BackpressurePolicy, ExecutionMode, ResourceStatus

# The contract enums (ResourceStatus, AppStatus, ExecutionMode, BackpressurePolicy,
# ExecutionStatus) are defined in hassette_wire — one definition, no mirrors. App authors import
# the public ones (ResourceStatus, ExecutionMode, BackpressurePolicy, ExecutionStatus) from
# hassette. This module keeps the non-contract enums and the constants that reference the moved
# ones.

DEFAULT_OVERLAP_MODE: ExecutionMode = ExecutionMode.SINGLE
"""Default overlap mode for registration/summary models when none is resolved yet."""


DEFAULT_BACKPRESSURE_POLICY: BackpressurePolicy = BackpressurePolicy.BLOCK
"""Default backpressure policy for registration/summary models when none is specified."""

TERMINAL_STATUSES: frozenset[ResourceStatus] = frozenset({ResourceStatus.STOPPED})
"""Resource has reached an end state — shutdown can skip the STOPPING transition."""

ACTIVE_STATUSES: frozenset[ResourceStatus] = frozenset(
    {ResourceStatus.NOT_STARTED, ResourceStatus.STARTING, ResourceStatus.RUNNING}
)
"""Resource is in normal lifecycle progression (not failed or stopped)."""


class ResourceRole(StrEnum):
    """The kind of framework component a resource is. Internal to the server; not part of the wire contract."""

    SERVICE = "service"
    """A long-running framework service with a ``serve()`` task, such as the Home Assistant connection or
    the database. A required one's failure ends the process."""

    RESOURCE = "resource"
    """A framework component that runs for the life of its owner, with no ``serve()`` task of its own."""

    APP = "app"
    """A user app instance."""


class ForgottenAwaitBehavior(StrEnum):
    """Controls what happens when a protected method is called without ``await``."""

    IGNORE = auto()
    """Suppress the warning entirely — the forgotten await is silently ignored."""

    WARN = auto()
    """Emit a ``HassetteForgottenAwaitWarning`` (default). Integrates with ``-W error``."""

    ERROR = auto()
    """Emit ``HassetteForgottenAwaitWarning`` in a form that ``filterwarnings("error")`` escalates
    to a raised exception. Under normal filters, behaves identically to ``WARN``."""


class BlockingIOBehavior(StrEnum):
    """Controls what happens when a blocking call is detected on the shared event loop."""

    IGNORE = auto()
    """Suppress detection entirely — no warning AND no ``blocking_events`` row is written.
    This is the deliberate exception to the persist-before-warn rule: ``IGNORE`` means
    "I know this app blocks; treat it as if detection never fired," so there is no audit
    trail for ignored events."""

    WARN = auto()
    """Emit a ``HassetteBlockingIOWarning`` (default). Integrates with ``-W error``."""

    ERROR = auto()
    """Emit ``HassetteBlockingIOWarning`` in a form that ``filterwarnings("error")`` escalates
    to a raised exception. Under normal filters, behaves identically to ``WARN`` — the framework
    does not raise on its own; escalation requires the caller to install the error filter
    (``-W error``, a pytest ``filterwarnings`` marker, or ``warnings.filterwarnings`` at startup).

    The effect of escalation differs by detection tier:

    - **Tier 2 (call-site interception)** detects *before* the blocking primitive runs, so an
      escalated warning raises at the call site and prevents the blocking call from executing.
    - **Tier 1 (loop watchdog)** is warn-after: the stall has already completed when the warning
      fires on the off-loop daemon thread. The daemon suppresses the escalation to stay alive, so
      ``ERROR`` cannot retroactively interrupt a Tier 1 stall — it only records and warns."""


class GuardOutcome(StrEnum):
    """The result of handing a trigger to an ``ExecutionModeGuard`` through ``run_through_guard``."""

    RAN = auto()
    """The invocation was started immediately."""

    QUEUED_ACCEPTED = auto()
    """A ``queued`` trigger was accepted into the pending queue; it will run later."""

    SUPPRESSED = auto()
    """A ``single`` re-fire was dropped because a prior invocation is still running."""

    DROPPED = auto()
    """A ``queued`` trigger was dropped because the pending queue is at its cap."""

    OWNER_STOPPED = auto()
    """The invocation's owner had stopped by the time the guard would have started it, so it didn't start."""


class Topic(StrEnum):
    """Event topic identifiers for the internal pub/sub bus."""

    # hassette events

    HASSETTE_EVENT_SERVICE_STATUS = "hassette.event.service_status"
    """A framework resource or service changed lifecycle status, such as starting, running, or failing"""

    HASSETTE_EVENT_WEBSOCKET_CONNECTED = "hassette.event.websocket_connected"
    """WebSocket connection established"""

    HASSETTE_EVENT_WEBSOCKET_DISCONNECTED = "hassette.event.websocket_disconnected"
    """WebSocket connection lost"""

    HASSETTE_EVENT_FILE_WATCHER = "hassette.event.file_watcher"
    """The file watcher service detected changes to watched app or config files, carrying the changed paths"""

    HASSETTE_EVENT_APP_LOAD_COMPLETED = "hassette.event.app_load_completed"
    """The app lifecycle service finished bootstrapping apps or applying a config or file change to them"""

    HASSETTE_EVENT_APP_STATE_CHANGED = "hassette.event.app_state_changed"
    """An app instance changed status, such as starting, running, stopping, or failing"""

    HASSETTE_EVENT_EXECUTION_COMPLETED = "hassette.event.execution_completed"
    """Handler or job execution persisted to the telemetry database"""

    HASSETTE_EVENT_INTEGRATION_COMMAND = "hassette.event.integration_command"
    """A press or toggle of an app-declared button or switch, sent to the declaring instance's handler"""

    # Home Assistant events

    HASS_EVENT_STATE_CHANGED = "hass.event.state_changed"
    """Home Assistant's ``state_changed`` event: an entity's state or attributes changed"""

    HASS_EVENT_CALL_SERVICE = "hass.event.call_service"
    """Home Assistant's ``call_service`` event: a service action was called"""

    HASS_EVENT_COMPONENT_LOADED = "hass.event.component_loaded"
    """Home Assistant's ``component_loaded`` event: an integration or platform finished loading"""

    HASS_EVENT_SERVICE_REGISTERED = "hass.event.service_registered"
    """Home Assistant's ``service_registered`` event: a new service action became available"""

    HASS_EVENT_SERVICE_REMOVED = "hass.event.service_removed"
    """Home Assistant's ``service_removed`` event: a service action was unregistered"""

    HASS_EVENT_LOGBOOK_ENTRY = "hass.event.logbook_entry"
    """Home Assistant's ``logbook_entry`` event: an entry was written to the logbook"""

    HASS_EVENT_USER_ADDED = "hass.event.user_added"
    """Home Assistant's ``user_added`` event: a Home Assistant user account was created"""

    HASS_EVENT_USER_REMOVED = "hass.event.user_removed"
    """Home Assistant's ``user_removed`` event: a Home Assistant user account was deleted"""

    HASS_EVENT_AUTOMATION_TRIGGERED = "hass.event.automation_triggered"
    """Home Assistant's ``automation_triggered`` event: a Home Assistant automation fired"""

    HASS_EVENT_SCRIPT_STARTED = "hass.event.script_started"
    """Home Assistant's ``script_started`` event: a Home Assistant script began running"""

    HASS_EVENT_HASSETTE_MESSAGE = "hass.event.hassette_message"
    """Messages sent to hassette apps with the hass-hassette integration's ``hassette.send`` action"""


class BlockReason(StrEnum):
    """Reasons an app may be intentionally blocked from starting."""

    ONLY_APP = auto()
    """Hassette is restricted to specific apps via ``run --app``, so this app is excluded."""


class ConnectionState(StrEnum):
    """Enumeration for WebSocket connection states."""

    DISCONNECTED = auto()
    """The WebSocket connection is not established."""

    CONNECTING = auto()
    """The WebSocket connection is being established."""

    WAITING_FOR_CORE = auto()
    """The socket is authenticated, but Home Assistant's core is still starting.

    Hassette stays on the socket and waits for the core to reach RUNNING before announcing the
    connection. Events from Home Assistant are dropped until then, as in CONNECTING.
    """

    CONNECTED = auto()
    """The WebSocket connection is established and active."""

    AUTH_FAILED = auto()
    """Home Assistant rejected the access token; Hassette stays up but no longer reconnects.

    Leaving this state takes a process restart, after fixing the token.
    """
