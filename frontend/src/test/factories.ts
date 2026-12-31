/**
 * Shared factory functions for test data objects.
 *
 * Each factory:
 * - Uses `satisfies` against the generated TypeScript type so missing required
 *   fields are caught by tsc at compile time, not silently left as undefined.
 * - Accepts `Partial<T>` overrides for flexible per-test customization.
 *
 * Use these instead of per-file factory functions to avoid duplication.
 * Config-page fixtures live in `config-fixtures.ts`.
 */

import type { components } from "../api/generated-types";
import type { ConnectedData, ExecutionCompletedData } from "../api/ws-types";
import { BUNDLE_VERSION, type ServiceStatusEntry } from "../state/store";
import type { ExecutionKind } from "../utils/app-routes";
import { MS_PER_SECOND } from "../utils/format";

/** Fixed epoch-seconds timestamp shared by factories that need a deterministic time value. */
export const FIXED_TEST_TIMESTAMP = 1700000000;

/** `status_counts` with every app status at zero. */
export const ZERO_STATUS_COUNTS = Object.freeze({
  running: 0,
  failed: 0,
  stopped: 0,
  disabled: 0,
  blocked: 0,
  degraded: 0,
  starting: 0,
  stopping: 0,
});

type ApiWrite = components["schemas"]["ApiWrite"];
type AppRun = components["schemas"]["AppRun"];
type AppSummary = components["schemas"]["AppSummary"];
type AppListResponse = components["schemas"]["AppListResponse"];
type AppGridEntry = components["schemas"]["AppGridEntry"];
type AppActivity = components["schemas"]["AppActivity"];
type AppActivityStats = components["schemas"]["AppActivityStats"];
type AppHealth = components["schemas"]["AppHealth"];
type ListenerSummary = components["schemas"]["ListenerSummary"];
type JobSummary = components["schemas"]["JobSummary"];
type LogEntry = components["schemas"]["LogEntry"];
type LogCountGroup = components["schemas"]["LogCountGroup"];
type TelemetryStatusResponse = components["schemas"]["TelemetryStatusResponse"];
type AppInstance = components["schemas"]["AppInstance"];
type Execution = components["schemas"]["Execution"];
type SystemStatusResponse = components["schemas"]["SystemStatusResponse"];
type ServiceInfo = components["schemas"]["ServiceInfo"];
type ConnectionOutage = components["schemas"]["ConnectionOutage"];
type DiagnosticsHistoryResponse = components["schemas"]["DiagnosticsHistoryResponse"];

export function createInstance(overrides: Partial<AppInstance> = {}): AppInstance {
  return {
    app_key: "test_app",
    instance_name: "inst_0",
    class_name: "TestApp",
    status: "running",
    error_message: null,
    error_traceback: null,
    owner_id: null,
    in_current_config: true,
    debug_capture: false,
    ...overrides,
  } satisfies AppInstance;
}

export function createAppSummary(overrides: Partial<AppSummary> = {}): AppSummary {
  return {
    app_key: "test_app",
    class_name: "TestApp",
    display_name: "Test App",
    filename: "test_app.py",
    enabled: true,
    autostart: true,
    status: "running",
    status_revision: 100,
    block_reason: null,
    instance_count: 1,
    instances: [],
    error_message: null,
    error_traceback: null,
    in_current_config: true,
    needs_restart_count: 0,
    ...overrides,
  } satisfies AppSummary;
}

export function createAppList(overrides: Partial<AppListResponse> = {}): AppListResponse {
  return {
    total: 1,
    status_counts: { ...ZERO_STATUS_COUNTS, running: 1 },
    apps: [createAppSummary()],
    only_apps: [],
    boot_id: "0123456789abcdef0123456789abcdef",
    entity_revision: 0,
    ...overrides,
  } satisfies AppListResponse;
}

export function createAppHealth(overrides: Partial<AppHealth> = {}): AppHealth {
  return {
    error_rate: 0,
    error_rate_class: "good",
    health_status: "excellent",
    last_activity_ts: null,
    handler_avg_duration_ms: null,
    job_avg_duration_ms: null,
    ...overrides,
  } satisfies AppHealth;
}

export function createAppActivityStats(overrides: Partial<AppActivityStats> = {}): AppActivityStats {
  return {
    handler_count: 3,
    job_count: 2,
    total_invocations: 10,
    total_errors: 0,
    total_timed_out: 0,
    total_executions: 5,
    total_job_errors: 0,
    total_job_timed_out: 0,
    health: createAppHealth({
      health_status: "good",
      last_activity_ts: FIXED_TEST_TIMESTAMP,
      handler_avg_duration_ms: 50,
    }),
    ...overrides,
  } satisfies AppActivityStats;
}

/** Every part computed by default; pass a part as `null` to model an enrichment that failed or didn't run. */
export function createAppActivity(overrides: Partial<AppActivity> = {}): AppActivity {
  return {
    stats: createAppActivityStats(),
    activity_buckets: [],
    last_error: { error: null, failed_instances: [], other_instances: [] },
    blocking_event_count: 0,
    newest_run: { run: null, other_instances: [] },
    last_action: { run: null, other_instances: [] },
    refused_calls: { count: 0, latest: null, instances: [], other_instances: [] },
    ...overrides,
  } satisfies AppActivity;
}

/** A successful handler run of `on_motion`, triggered by a motion sensor, that made no calls. */
export function createAppRun(overrides: Partial<AppRun> = {}): AppRun {
  return {
    execution: createExecution("handler", {
      execution_id: "run-1",
      trigger: {
        topic: "hass.event.state_changed",
        entity_id: "binary_sensor.stair_motion",
        old_value: "on",
        new_value: "off",
      },
    }),
    handler: { kind: "handler", id: 1, name: "on_motion", handler_method: "on_motion", instance_name: "inst_0" },
    trigger_type: null,
    trigger_label: null,
    trigger_detail: null,
    calls: [],
    call_count: 0,
    ...overrides,
  } satisfies AppRun;
}

export function createApiWrite(overrides: Partial<ApiWrite> = {}): ApiWrite {
  return {
    write_id: "write-1",
    app_key: "test_app",
    instance_name: "inst_0",
    execution_id: "run-1",
    kind: "call_service",
    operation: "light.turn_off",
    target: { entity_id: ["light.stair_ceiling"] },
    data: null,
    outcome: "success",
    error_code: null,
    error_message: null,
    context_id: null,
    sent_ts: FIXED_TEST_TIMESTAMP,
    resolved_ts: FIXED_TEST_TIMESTAMP,
    ...overrides,
  } satisfies ApiWrite;
}

export function createAppGridEntry(
  overrides: { app?: Partial<AppSummary>; activity?: Partial<AppActivity> } = {},
): AppGridEntry {
  return {
    app: createAppSummary(overrides.app),
    activity: createAppActivity(overrides.activity),
  } satisfies AppGridEntry;
}

/** Grid entry for `appKey` (and optionally `status`), everything else defaulted. */
export function createGridEntryFor(appKey: string, status?: AppSummary["status"]): AppGridEntry {
  // Live status overlays the cached instances, so the app needs one named like the default instance.
  const instances = [createInstance({ app_key: appKey })];
  return createAppGridEntry({
    app: status === undefined ? { app_key: appKey, instances } : { app_key: appKey, status, instances },
  });
}

/** Body of a `GET /api/telemetry/app-grid` response holding `entries` (no `since` echo). */
export function createAppGridResponse(...entries: AppGridEntry[]): { apps: AppGridEntry[] } {
  return { apps: entries };
}

export function createListener(overrides: Partial<ListenerSummary> = {}): ListenerSummary {
  return {
    listener_id: 1,
    app_key: "test_app",
    instance_name: "inst_0",
    topic: "state_changed",
    listener_kind: "state change",
    handler_method: "on_state_change",
    total_invocations: 0,
    successful: 0,
    failed: 0,
    di_failures: 0,
    cancelled: 0,
    timed_out: 0,
    refused_call_count: 0,
    thread_leaked: 0,
    avg_duration_ms: 0,
    min_duration_ms: null,
    max_duration_ms: null,
    total_duration_ms: 0,
    predicate_description: null,
    human_description: null,
    filters: [],
    debounce: null,
    throttle: null,
    once: 0,
    mode: "single",
    backpressure: "block",
    suppressed_count: 0,
    dropped_count: 0,
    backpressure_dropped_count: 0,
    last_invoked_at: null,
    last_error_message: null,
    last_error_type: null,
    source_location: "test_app.py:10",
    registration_source: null,
    handler_summary: "on_state_change()",
    source_tier: "app",
    immediate: 0,
    duration: null,
    target: null,
    last_error_traceback: null,
    ...overrides,
  } satisfies ListenerSummary;
}

export function createJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    job_id: 1,
    app_key: "test_app",
    instance_name: "inst_0",
    job_name: "test_job",
    handler_method: "run_task",
    trigger_type: "interval",
    trigger_label: "every 60s",
    trigger_detail: null,
    args_json: "[]",
    kwargs_json: "{}",
    source_location: "test_app.py:20",
    registration_source: null,
    source_tier: "app",
    predicate_description: null,
    human_description: null,
    total_executions: 0,
    successful: 0,
    failed: 0,
    cancelled: 0,
    timed_out: 0,
    refused_call_count: 0,
    skipped: 0,
    thread_leaked: 0,
    last_executed_at: null,
    total_duration_ms: 0,
    avg_duration_ms: 0,
    group: null,
    schedule_status: "scheduled",
    schedule_status_reason: null,
    next_run: null,
    fire_at: null,
    jitter: null,
    last_error_message: null,
    last_error_type: null,
    last_error_ts: null,
    last_error_traceback: null,
    min_duration_ms: null,
    max_duration_ms: null,
    mode: "single",
    suppressed_count: 0,
    dropped_count: 0,
    ...overrides,
  } satisfies JobSummary;
}

export function createLogEntry(overrides: Partial<LogEntry> = {}): LogEntry {
  return {
    id: 1,
    seq: 1,
    timestamp: FIXED_TEST_TIMESTAMP,
    level: "INFO",
    logger_name: "hassette.test",
    func_name: "test_func",
    file_name: "test_app.py",
    lineno: 1,
    message: "test log message",
    stack: null,
    exc_info: null,
    app_key: null,
    ...overrides,
  } satisfies LogEntry;
}

export function createExecutionCompletedPayload(
  overrides: Partial<ExecutionCompletedData> = {},
): ExecutionCompletedData {
  return {
    kind: "job",
    job_id: 1,
    app_key: "test_app",
    status: "success",
    duration_ms: 75,
    error_type: null,
    thread_leaked: false,
    ...overrides,
  } satisfies ExecutionCompletedData;
}

export function createTelemetryStatus(overrides: Partial<TelemetryStatusResponse> = {}): TelemetryStatusResponse {
  return {
    degraded: false,
    dropped_overflow: 0,
    dropped_exhausted: 0,
    dropped_shutdown: 0,
    dropped_filtered: 0,
    error_handler_failures: 0,
    ...overrides,
  } satisfies TelemetryStatusResponse;
}

/** A fully healthy `/api/health` response: connected, bootstrap released, nothing dropped. */
export function createSystemStatus(overrides: Partial<SystemStatusResponse> = {}): SystemStatusResponse {
  return {
    status: "ok",
    websocket_connected: true,
    bootstrap_released: true,
    uptime_seconds: 120,
    entity_count: 10,
    app_count: 2,
    services: [],
    version: "1.0.0",
    api_schema_version: 1,
    boot_issues: [],
    log_queue_drops: 0,
    db_write_queue_drops: 0,
    log_persistence_active: true,
    pending_wait_for_count: 0,
    unread_files: [],
    settings_needing_restart: [],
    ...overrides,
  } satisfies SystemStatusResponse;
}

/** The store's `restartEpochSeconds` for a server that has been up `uptimeSeconds` as of now. */
export function restartEpochFor(uptimeSeconds: number): number {
  return Date.now() / MS_PER_SECOND - uptimeSeconds;
}

/** The WS `connected` message's data. Defaults to the bundle's own version, so the data only signals an update when overridden. */
export function createConnectedData(overrides: Partial<ConnectedData> = {}): ConnectedData {
  return {
    uptime_seconds: 42,
    entity_count: 0,
    app_count: 0,
    version: BUNDLE_VERSION,
    ...overrides,
  };
}

export function createExecution(kind: ExecutionKind, overrides: Partial<Execution> = {}): Execution {
  const kindFields =
    kind === "handler"
      ? { kind: "handler" as const, listener_id: 1, job_id: null, duration_ms: 50 }
      : { kind: "job" as const, listener_id: null, job_id: 1, duration_ms: 75 };
  return {
    ...kindFields,
    execution_start_ts: FIXED_TEST_TIMESTAMP,
    status: "success",
    source_tier: "app",
    error_type: null,
    error_message: null,
    execution_id: null,
    trigger: null,
    retry_count: 0,
    attempt_number: 1,
    args_json: "[]",
    kwargs_json: "{}",
    thread_leaked: false,
    call_count: 0,
    refused_call_count: 0,
    ...overrides,
  } satisfies Execution;
}

export function createDiagnosticsHistory(
  overrides: Partial<DiagnosticsHistoryResponse> = {},
): DiagnosticsHistoryResponse {
  return {
    restarts: [],
    outages: [],
    service_failures: [],
    freezes: [],
    freeze_count: 0,
    ...overrides,
  } satisfies DiagnosticsHistoryResponse;
}

/** A lost Home Assistant connection that came back at `ended_ts`, `duration_seconds` after it dropped. */
export function createConnectionOutage(
  ended_ts: number,
  duration_seconds: number,
  overrides: Partial<ConnectionOutage> = {},
): ConnectionOutage {
  return {
    started_ts: ended_ts - duration_seconds,
    ended_ts,
    duration_seconds,
    ending: "reconnected",
    rows_missing: false,
    ...overrides,
  } satisfies ConnectionOutage;
}

/** A service as the REST `/api/services` seed reports it. */
export function createServiceInfo(overrides: Partial<ServiceInfo> = {}): ServiceInfo {
  return {
    name: "bus",
    status: "running",
    ready_phase: null,
    ...overrides,
  } satisfies ServiceInfo;
}

/** A service as the live WS status stream reports it — richer than the REST seed. */
export function createServiceStatusEntry(overrides: Partial<ServiceStatusEntry> = {}): ServiceStatusEntry {
  return {
    resource_name: "bus",
    status: "running",
    previous_status: null,
    exception: null,
    ready: true,
    ready_phase: null,
    ...overrides,
  } satisfies ServiceStatusEntry;
}

export function createLogCountGroup(overrides: Partial<LogCountGroup> = {}): LogCountGroup {
  return {
    app_key: "stair_lights",
    handler_method: null,
    handler_kind: null,
    level: "INFO",
    author: "app",
    count: 1,
    latest_timestamp: FIXED_TEST_TIMESTAMP,
    ...overrides,
  };
}
