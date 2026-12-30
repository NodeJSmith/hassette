"""Wire contract for the Hassette HTTP and WebSocket API.

This package holds every model, enum, and Literal that a served HTTP response or WebSocket
message uses: request/response bodies, WS payloads, and the vocabulary they're built from
(status enums, open-set Literals, and ``CliFormat``). Consumers — the server, the client
package, and the HA companion integration — import from the package root
(``from hassette_wire import JobSummary``), not from a submodule.

Class names follow the role a type plays, so a new type's name follows from the rule:

- A type describing one domain object (an app, instance, health, activity, source, job, listener,
  execution, log entry, finding, frame, service, boot issue) is a bare noun wherever it appears,
  returned alone, in a list, or nested. The row type of a list endpoint is also a record
  (``AppGridEntry``, ``ActivityFeedEntry``), even when it composes other records.
- Everything else served over HTTP ends in ``Response`` or ``Request``: collections, aggregate
  views that bundle several things for one endpoint, probes, and acknowledgements.
- A WebSocket payload ends in ``Data``; the envelope carrying it ends in ``WsMessage``.
- ``ProblemDetail`` keeps its RFC 9457 name.
- No wire class reuses a public ``hassette`` name.

A wire field added after the first published ``hassette-wire`` release must be optional with a
default, so a client built against a newer release — one that already expects the field — can
still parse a response from a server still running the older release that hasn't added it yet.
Adding a new enum member or a new value to an open-set Literal is a version-skew change in the
opposite direction: an older client parsing a newer server's response needs to tolerate a value
it doesn't recognize. Response fields typed with an enum or open-set Literal accept such a value as
an ``UnknownValue`` when validated with ``context=LENIENT_CONTEXT`` and reject it otherwise, so a
client opts in by passing it. The published JSON schemas describe what the server emits, so they
list these fields as closed sets even though a lenient client accepts more. ``SourceTier``,
``LogLevel`` and ``LogAuthor`` are closed: adding a value to any of them is a breaking change.

The automated wire-compatibility check enforces these rules for both the HTTP contract and the WS
messages. The WS messages carry one more rule: a client must ignore a message whose ``type`` it
doesn't recognize, because a newer server may send message types an older client has never seen.
That is what makes adding a message type compatible; removing or renaming one is a breaking change.
"""

from hassette_wire.apps import (
    ActionResponse,
    AppConfigResponse,
    AppInstance,
    AppListResponse,
    AppReloadResult,
    AppSource,
    AppSummary,
    DebugCaptureRequest,
    DebugCaptureResponse,
    DeclaredEntity,
    EntityCommandResponse,
    EntityNamesResponse,
    InstanceDebugCapture,
    InstanceOutcome,
    NeedsRestart,
    ReloadCounts,
    ReloadRequest,
    ReloadResponse,
)
from hassette_wire.auth import MAX_SESSION_TOKEN_LENGTH, SessionRequest, SessionResponse
from hassette_wire.blocking import (
    BlockingFinding,
    BlockingFindingsResponse,
    BlockingFrameRef,
    BlockingInstanceRef,
    BlockingTier,
    HandlerRef,
    StackFrame,
    UnattributedBlockingResponse,
    UnattributedReason,
    UnattributedStall,
)
from hassette_wire.cli_format import CliFormat, CliFormatStyle
from hassette_wire.config import ConfigSchemaResponse, PendingRestartSetting, SettingSource
from hassette_wire.entities import EntityHistoryResponse, EntityHistoryState
from hassette_wire.enums import (
    AppStatus,
    BackpressurePolicy,
    ExecutionMode,
    ExecutionStatus,
    ResourceStatus,
    ScheduleStatus,
    ScheduleStatusReason,
)
from hassette_wire.health import (
    API_SCHEMA_VERSION,
    BootIssue,
    LivenessResponse,
    ReadinessResponse,
    ServiceInfo,
    SystemStatusResponse,
)
from hassette_wire.lenient import LENIENT_CONTEXT, UnknownValue
from hassette_wire.literals import (
    ApiWriteKind,
    ApiWriteOutcome,
    AppAction,
    CallTargetKind,
    ErrorRateClass,
    ExecutionKind,
    HealthStatus,
    InstanceResult,
    IntegrationPlatformName,
    ListenerKind,
    ListenerMissReason,
    LogAuthor,
    LogLevel,
    QueryAuthor,
    QueryLogSort,
    QuerySourceTier,
    SettingSourceKind,
    SourceTier,
    SystemHealthStatus,
)
from hassette_wire.logs import (
    ExecutionDetailResponse,
    LogCountGroup,
    LogCounts,
    LogEntry,
    LogLevelRequest,
    LogLevelResponse,
    LogPage,
)
from hassette_wire.problems import ProblemCode, ProblemDetail
from hassette_wire.telemetry import (
    WINDOWED_ACTIVITY_PARTS,
    ActivityBucket,
    ActivityFeedEntry,
    ApiWrite,
    AppActivity,
    AppActivityStats,
    AppGridEntry,
    AppGridResponse,
    AppHealth,
    AppRun,
    AppRunResult,
    CalledDevice,
    CausingWrite,
    DeviceCall,
    DeviceCallsResponse,
    Execution,
    ExecutionTrigger,
    JobSummary,
    JobTriggerResponse,
    LastError,
    LastErrorResult,
    ListenerMiss,
    ListenerSummary,
    RefusedCall,
    RefusedCalls,
    TelemetryStatusResponse,
    requested_activity_parts,
)
from hassette_wire.ws import (
    AppsChangedData,
    AppsChangedWsMessage,
    AppStatusChangedData,
    AppStatusChangedWsMessage,
    ConnectedData,
    ConnectedWsMessage,
    ConnectivityData,
    ConnectivityWsMessage,
    EntityStateChangedData,
    EntityStateChangedWsMessage,
    ExecutionCompletedData,
    ExecutionCompletedWsMessage,
    LogHintWsMessage,
    ServiceStatusData,
    ServiceStatusWsMessage,
    WsServerMessage,
)

__all__ = [
    "API_SCHEMA_VERSION",
    "LENIENT_CONTEXT",
    "MAX_SESSION_TOKEN_LENGTH",
    "WINDOWED_ACTIVITY_PARTS",
    "ActionResponse",
    "ActivityBucket",
    "ActivityFeedEntry",
    "ApiWrite",
    "ApiWriteKind",
    "ApiWriteOutcome",
    "AppAction",
    "AppActivity",
    "AppActivityStats",
    "AppConfigResponse",
    "AppGridEntry",
    "AppGridResponse",
    "AppHealth",
    "AppInstance",
    "AppListResponse",
    "AppReloadResult",
    "AppRun",
    "AppRunResult",
    "AppSource",
    "AppStatus",
    "AppStatusChangedData",
    "AppStatusChangedWsMessage",
    "AppSummary",
    "AppsChangedData",
    "AppsChangedWsMessage",
    "BackpressurePolicy",
    "BlockingFinding",
    "BlockingFindingsResponse",
    "BlockingFrameRef",
    "BlockingInstanceRef",
    "BlockingTier",
    "BootIssue",
    "CallTargetKind",
    "CalledDevice",
    "CausingWrite",
    "CliFormat",
    "CliFormatStyle",
    "ConfigSchemaResponse",
    "ConnectedData",
    "ConnectedWsMessage",
    "ConnectivityData",
    "ConnectivityWsMessage",
    "DebugCaptureRequest",
    "DebugCaptureResponse",
    "DeclaredEntity",
    "DeviceCall",
    "DeviceCallsResponse",
    "EntityCommandResponse",
    "EntityHistoryResponse",
    "EntityHistoryState",
    "EntityNamesResponse",
    "EntityStateChangedData",
    "EntityStateChangedWsMessage",
    "ErrorRateClass",
    "Execution",
    "ExecutionCompletedData",
    "ExecutionCompletedWsMessage",
    "ExecutionDetailResponse",
    "ExecutionKind",
    "ExecutionMode",
    "ExecutionStatus",
    "ExecutionTrigger",
    "HandlerRef",
    "HealthStatus",
    "InstanceDebugCapture",
    "InstanceOutcome",
    "InstanceResult",
    "IntegrationPlatformName",
    "JobSummary",
    "JobTriggerResponse",
    "LastError",
    "LastErrorResult",
    "ListenerKind",
    "ListenerMiss",
    "ListenerMissReason",
    "ListenerSummary",
    "LivenessResponse",
    "LogAuthor",
    "LogCountGroup",
    "LogCounts",
    "LogEntry",
    "LogHintWsMessage",
    "LogLevel",
    "LogLevelRequest",
    "LogLevelResponse",
    "LogPage",
    "NeedsRestart",
    "PendingRestartSetting",
    "ProblemCode",
    "ProblemDetail",
    "QueryAuthor",
    "QueryLogSort",
    "QuerySourceTier",
    "ReadinessResponse",
    "RefusedCall",
    "RefusedCalls",
    "ReloadCounts",
    "ReloadRequest",
    "ReloadResponse",
    "ResourceStatus",
    "ScheduleStatus",
    "ScheduleStatusReason",
    "ServiceInfo",
    "ServiceStatusData",
    "ServiceStatusWsMessage",
    "SessionRequest",
    "SessionResponse",
    "SettingSource",
    "SettingSourceKind",
    "SourceTier",
    "StackFrame",
    "SystemHealthStatus",
    "SystemStatusResponse",
    "TelemetryStatusResponse",
    "UnattributedBlockingResponse",
    "UnattributedReason",
    "UnattributedStall",
    "UnknownValue",
    "WsServerMessage",
    "requested_activity_parts",
]
