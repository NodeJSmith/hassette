/** Typed API endpoint functions for all Hassette REST endpoints. */

import { DETAIL_FETCH_LIMIT } from "../utils/constants";
import { apiFetch, apiPost, BASE_URL } from "./client";
import type { ConfigRecord, SchemaNode } from "./config-view-types";
import type { components, operations } from "./generated-types";

export type AppStatus = components["schemas"]["AppStatus"];
export type ResourceStatus = components["schemas"]["ResourceStatus"];
export type AppManifest = components["schemas"]["AppSummary"];
export type AppInstance = components["schemas"]["AppInstance"];
export type NeedsRestart = components["schemas"]["NeedsRestart"];
export type ManifestListResponse = components["schemas"]["AppListResponse"];
export type ListenerData = components["schemas"]["ListenerSummary"];
export type AppGridEntry = components["schemas"]["AppGridEntry"];
export type AppActivity = components["schemas"]["AppActivity"];
export type AppRun = components["schemas"]["AppRun"];
export type ApiWrite = components["schemas"]["ApiWrite"];
export type EntityNames = components["schemas"]["EntityNamesResponse"];
export type DeviceCall = components["schemas"]["DeviceCall"];
export type DeviceCalls = components["schemas"]["DeviceCallsResponse"];
export type CalledDevice = components["schemas"]["CalledDevice"];
export type AppGridResponse = components["schemas"]["AppGridResponse"];
export type JobData = components["schemas"]["JobSummary"];
export type ExecutionData = components["schemas"]["Execution"];
export type TelemetryStatus = components["schemas"]["TelemetryStatusResponse"];
export type LogEntry = components["schemas"]["LogEntry"];
// The config schema rides in a `dict[str, Any]` field, so the generated type is a bare
// index signature. Narrow it to `SchemaNode` here — the single boundary where the config
// view's shape is asserted — so consumers read typed fields without per-call-site casts.
export type AppConfigData = Omit<components["schemas"]["AppConfigResponse"], "config_schema"> & {
  config_schema?: SchemaNode | null;
};
export type AppSourceData = components["schemas"]["AppSource"];
export type ActivityFeedEntryData = components["schemas"]["ActivityFeedEntry"];
export type AppHealthData = components["schemas"]["AppHealth"];
export type ActionResponse = components["schemas"]["ActionResponse"];
export type ReloadResponse = components["schemas"]["ReloadResponse"];
export type JobTriggerResponse = components["schemas"]["JobTriggerResponse"];
// The server sends every field, including the ones the wire model gives a default.
export type SystemConfig = Required<
  Omit<components["schemas"]["ConfigSchemaResponse"], "config_schema" | "config_values">
> & {
  config_schema: SchemaNode;
  config_values: ConfigRecord;
};
export type SystemStatus = components["schemas"]["SystemStatusResponse"];
export type BootIssue = components["schemas"]["BootIssue"];
export type BlockingFindingsData = components["schemas"]["BlockingFindingsResponse"];
export type BlockingFinding = components["schemas"]["BlockingFinding"];
export type StackFrame = components["schemas"]["StackFrame"];
export type BlockingFrameRef = components["schemas"]["BlockingFrameRef"];
export type UnattributedBlockingData = components["schemas"]["UnattributedBlockingResponse"];
export type UnattributedStall = components["schemas"]["UnattributedStall"];

/** App-relative; resolve it with `resolveWsUrl` (`lib/base-path.ts`). */
export const WS_PATH = `${BASE_URL}/ws`;

function buildUrl(path: string, params: Record<string, string | number | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined) search.set(key, String(value));
  }
  const qs = search.toString();
  return qs ? `${path}?${qs}` : path;
}

const appPath = (appKey: string) => `/apps/${encodeURIComponent(appKey)}`;
const telemetryAppPath = (appKey: string) => `/telemetry/app/${encodeURIComponent(appKey)}`;

export const getAppManifests = () => apiFetch<ManifestListResponse>("/apps");

export const getAppManifest = (appKey: string) => apiFetch<AppManifest>(appPath(appKey));

export const startApp = (appKey: string) => apiPost<ActionResponse>(`${appPath(appKey)}/start`);
export const stopApp = (appKey: string) => apiPost<ActionResponse>(`${appPath(appKey)}/stop`);
export const reloadAllApps = () => apiPost<ReloadResponse>("/apps/reload");
export const reloadChangedApps = () => {
  const body: components["schemas"]["ReloadRequest"] = { changed_only: true };
  return apiPost<ReloadResponse>("/apps/reload", body);
};
export const reloadApp = (appKey: string) => apiPost<ActionResponse>(`${appPath(appKey)}/reload`);

export const startInstance = (appKey: string, instanceName: string) =>
  apiPost<ActionResponse>(`${appPath(appKey)}/instances/${encodeURIComponent(instanceName)}/start`);
export const stopInstance = (appKey: string, instanceName: string) =>
  apiPost<ActionResponse>(`${appPath(appKey)}/instances/${encodeURIComponent(instanceName)}/stop`);
export const reloadInstance = (appKey: string, instanceName: string) =>
  apiPost<ActionResponse>(`${appPath(appKey)}/instances/${encodeURIComponent(instanceName)}/reload`);

export const getAppConfig = (appKey: string, signal?: AbortSignal) =>
  apiFetch<AppConfigData>(`${appPath(appKey)}/config`, { signal });

export const getAppSource = (appKey: string, signal?: AbortSignal) =>
  apiFetch<AppSourceData>(`${appPath(appKey)}/source`, { signal });

export const getAppListeners = (appKey: string, instanceName?: string, since?: number | null, signal?: AbortSignal) =>
  apiFetch<ListenerData[]>(buildUrl(`${telemetryAppPath(appKey)}/listeners`, { instance_name: instanceName, since }), {
    signal,
  });

export const getAppJobs = (appKey: string, instanceName?: string, since?: number | null, signal?: AbortSignal) =>
  apiFetch<JobData[]>(buildUrl(`${telemetryAppPath(appKey)}/jobs`, { instance_name: instanceName, since }), {
    signal,
  });

/** Omit `instanceName` for findings across every instance (the multi-instance parent overview). */
export const getAppBlockingFindings = (
  appKey: string,
  instanceName: string | undefined,
  since?: number | null,
  signal?: AbortSignal,
) =>
  apiFetch<BlockingFindingsData>(
    buildUrl(`${telemetryAppPath(appKey)}/blocking`, { instance_name: instanceName, since }),
    { signal },
  );

export const getUnattributedBlocking = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<UnattributedBlockingData>(buildUrl("/telemetry/blocking/unattributed", { since }), { signal });

export const getAppActivity = (
  appKey: string,
  instanceName?: string,
  limit = DETAIL_FETCH_LIMIT,
  since?: number | null,
  signal?: AbortSignal,
) =>
  apiFetch<ActivityFeedEntryData[]>(
    buildUrl(`${telemetryAppPath(appKey)}/activity`, { instance_name: instanceName, limit, since }),
    { signal },
  );

export const getAppHealth = (appKey: string, instanceName?: string, since?: number | null, signal?: AbortSignal) =>
  apiFetch<AppHealthData>(buildUrl(`${telemetryAppPath(appKey)}/health`, { instance_name: instanceName, since }), {
    signal,
  });

export const getListenerExecutions = (
  listenerId: number,
  limit = DETAIL_FETCH_LIMIT,
  since?: number | null,
  signal?: AbortSignal,
) =>
  apiFetch<ExecutionData[]>(buildUrl(`/telemetry/listener/${listenerId}/executions`, { limit, since }), {
    signal,
  });

export const getJobExecutions = (
  jobId: number,
  limit = DETAIL_FETCH_LIMIT,
  since?: number | null,
  signal?: AbortSignal,
) => apiFetch<ExecutionData[]>(buildUrl(`/telemetry/job/${jobId}/executions`, { limit, since }), { signal });

export const getExecutionById = (executionId: string, signal?: AbortSignal) =>
  apiFetch<ExecutionData | null>(`/telemetry/execution/${executionId}`, { signal });

export const getAppGrid = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<AppGridResponse>(buildUrl("/telemetry/app-grid", { since }), { signal });

export const getEntityNames = (signal?: AbortSignal) => apiFetch<EntityNames>("/entities/names", { signal });

export const getDeviceCalls = (search: string, since: number | null, limit: number, signal?: AbortSignal) =>
  apiFetch<DeviceCalls>(buildUrl("/calls", { search, since, limit }), { signal });

export const getCalledDevices = (search: string, since: number | null, signal?: AbortSignal) =>
  apiFetch<CalledDevice[]>(buildUrl("/calls/devices", { search, since }), { signal });

export const getTelemetryStatus = (signal?: AbortSignal) => apiFetch<TelemetryStatus>("/telemetry/status", { signal });

export const getConfig = () => apiFetch<SystemConfig>("/config");

export type LogAuthorQuery = NonNullable<
  NonNullable<operations["get_logs_api_logs_recent_get"]["parameters"]["query"]>["author"]
>;

interface LogFilterParams {
  level?: string;
  appKey?: string;
  limit?: number;
  since?: number | null;
  executionId?: string | null;
  /** Omit for the server's default view (app lines plus framework lines at WARNING and above). */
  author?: LogAuthorQuery;
}

const buildLogFilterParams = (params?: LogFilterParams) => ({
  level: params?.level,
  app_key: params?.appKey,
  limit: params?.limit,
  since: params?.since,
  execution_id: params?.executionId,
  author: params?.author,
});

export const getRecentLogs = (params?: LogFilterParams, signal?: AbortSignal) =>
  apiFetch<LogEntry[]>(buildUrl("/logs/recent", buildLogFilterParams(params)), { signal });

export const getAllListeners = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<ListenerData[]>(buildUrl("/bus/listeners", { since }), { signal });

export const getAllJobs = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<JobData[]>(buildUrl("/scheduler/jobs", { since }), { signal });

export const triggerJob = (jobId: number) => apiPost<JobTriggerResponse>(`/scheduler/jobs/${jobId}/trigger`);

export const getSystemStatus = (signal?: AbortSignal) => apiFetch<SystemStatus>("/health", { signal });
