/** Typed API endpoint functions for all Hassette REST endpoints. */

import { apiDelete, apiFetch, apiPost, apiPut, BASE_URL } from "./client";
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
export type TimelineResponse = components["schemas"]["TimelineResponse"];
export type TimelineEntry = TimelineResponse["entries"][number];
export type TimelineEntryType = TimelineEntry["type"];
export type TimelineCounts = components["schemas"]["TimelineCountsResponse"];
export type TimelineHandlerCounts = components["schemas"]["TimelineHandlerCounts"];
export type FailureRepeat = components["schemas"]["FailureRepeatResponse"];
export type ExecutionDetail = components["schemas"]["ExecutionDetailResponse"];
export type ApiWrite = components["schemas"]["ApiWrite"];
export type EntityNames = components["schemas"]["EntityNamesResponse"];
export type TargetCall = components["schemas"]["TargetCall"];
export type TargetCalls = components["schemas"]["TargetCallsResponse"];
export type CalledTarget = components["schemas"]["CalledTarget"];
export type AppGridResponse = components["schemas"]["AppGridResponse"];
export type JobData = components["schemas"]["JobSummary"];
export type TelemetryStatus = components["schemas"]["TelemetryStatusResponse"];
export type LogEntry = components["schemas"]["LogEntry"];
// The config schema rides in a `dict[str, Any]` field, so the generated type is a bare
// index signature. Narrow it to `SchemaNode` here — the single boundary where the config
// view's shape is asserted — so consumers read typed fields without per-call-site casts.
export type AppConfigData = Required<Omit<components["schemas"]["AppConfigResponse"], "config_schema">> & {
  config_schema?: SchemaNode | null;
};
export type AppSourceData = components["schemas"]["AppSource"];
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
export type DiagnosticsHistory = components["schemas"]["DiagnosticsHistoryResponse"];
export type Freeze = components["schemas"]["Freeze"];
export type CounterHistory = components["schemas"]["CounterHistoryResponse"];
export type CounterTotal = components["schemas"]["CounterTotal"];
export type AuthStatus = components["schemas"]["AuthStatusResponse"];
export type Account = components["schemas"]["AccountResponse"];
export type ApiToken = components["schemas"]["ApiTokenInfo"];
export type CreatedToken = components["schemas"]["CreatedTokenResponse"];
export type CounterSlice = components["schemas"]["CounterSlice"];

/** App-relative; resolve it with `resolveWsUrl` (`lib/base-path.ts`). */
export const WS_PATH = `${BASE_URL}/ws`;

/** A URL with what's set as its query; a list repeats its parameter for each value. */
function buildUrl(
  path: string,
  params: Record<string, string | number | readonly string[] | null | undefined>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined) continue;
    if (typeof value === "object") value.forEach((item) => search.append(key, item));
    else search.set(key, String(value));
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

/** The newest run of each handler and job, newest first, with the calls it made. */
export const getLastRuns = (appKey: string, instanceName?: string, since?: number | null, signal?: AbortSignal) =>
  apiFetch<AppRun[]>(buildUrl(`${telemetryAppPath(appKey)}/last-runs`, { instance_name: instanceName, since }), {
    signal,
  });

export const getDiagnosticsHistory = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<DiagnosticsHistory>(buildUrl("/diagnostics/history", { since }), { signal });

/** `currentSession` keeps only what was counted since Hassette last started, whatever `since` says. */
export const getCounterHistory = (since: number | null, currentSession: boolean, signal?: AbortSignal) =>
  apiFetch<CounterHistory>(
    buildUrl("/diagnostics/counters", { since, current_session: currentSession ? "true" : null }),
    { signal },
  );

export const getAppGrid = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<AppGridResponse>(buildUrl("/telemetry/app-grid", { since }), { signal });

export const getEntityNames = (signal?: AbortSignal) => apiFetch<EntityNames>("/entities/names", { signal });

export type CallTargetKind = NonNullable<
  NonNullable<operations["get_target_calls_api_calls_get"]["parameters"]["query"]>["target_kind"]
>;

/** Which calls to list: those to every target a search matches, or to one target. */
export type CallsRequest = { search: string } | { target_kind: CallTargetKind; target_id: string };

export const getTargetCalls = (request: CallsRequest, since: number | null, limit: number, signal?: AbortSignal) =>
  apiFetch<TargetCalls>(buildUrl("/calls", { ...request, since, limit }), { signal });

export const getCalledTargets = (search: string, since: number | null, signal?: AbortSignal) =>
  apiFetch<CalledTarget[]>(buildUrl("/calls/targets", { search, since }), { signal });

export const getTelemetryStatus = (signal?: AbortSignal) => apiFetch<TelemetryStatus>("/telemetry/status", { signal });

export const getConfig = () => apiFetch<SystemConfig>("/config");

export type LogPage = components["schemas"]["LogPage"];
export type LogCounts = components["schemas"]["LogCounts"];
export type LogCountGroup = components["schemas"]["LogCountGroup"];
export type LogsQuery = NonNullable<operations["get_log_page_api_logs_get"]["parameters"]["query"]>;
export type LogCountsQuery = NonNullable<operations["get_log_counts_api_logs_counts_get"]["parameters"]["query"]>;

export const getLogs = (query: LogsQuery, signal?: AbortSignal) =>
  apiFetch<LogPage>(buildUrl("/logs", query), { signal });

export const getLogCounts = (query: LogCountsQuery, signal?: AbortSignal) =>
  apiFetch<LogCounts>(buildUrl("/logs/counts", query), { signal });

export const getAllListeners = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<ListenerData[]>(buildUrl("/bus/listeners", { since }), { signal });

export const getAllJobs = (since?: number | null, signal?: AbortSignal) =>
  apiFetch<JobData[]>(buildUrl("/scheduler/jobs", { since }), { signal });

export const triggerJob = (jobId: number) => apiPost<JobTriggerResponse>(`/scheduler/jobs/${jobId}/trigger`);

export const getSystemStatus = (signal?: AbortSignal) => apiFetch<SystemStatus>("/health", { signal });

export type TimelineShow = NonNullable<
  NonNullable<operations["get_timeline_api_timeline_get"]["parameters"]["query"]>["show"]
>[number];

export interface TimelineQuery {
  appKey: string;
  instanceName?: string;
  since?: number | null;
  include: readonly TimelineEntryType[];
  handler?: readonly string[];
  show?: readonly TimelineShow[];
  search?: string;
  /** False leaves out an interval job's successful runs with no refused call. */
  routine?: boolean;
  missReason?: "filter";
  /** List only the newest of identical failures, with how many there are in its `repeats`. */
  foldFailures?: boolean;
  limit?: number;
  cursor?: string | null;
}

export const getTimeline = (query: TimelineQuery, signal?: AbortSignal) => {
  const params = new URLSearchParams({ app_key: query.appKey });
  if (query.instanceName !== undefined) params.set("instance_name", query.instanceName);
  if (query.since !== null && query.since !== undefined) params.set("since", String(query.since));
  for (const type of query.include) params.append("include", type);
  for (const handler of query.handler ?? []) params.append("handler", handler);
  for (const show of query.show ?? []) params.append("show", show);
  if (query.search) params.set("search", query.search);
  if (query.routine !== undefined) params.set("routine", String(query.routine));
  if (query.missReason) params.set("miss_reason", query.missReason);
  if (query.foldFailures) params.set("fold_failures", "true");
  if (query.limit !== undefined) params.set("limit", String(query.limit));
  if (query.cursor) params.set("cursor", query.cursor);
  return apiFetch<TimelineResponse>(`/timeline?${params.toString()}`, { signal });
};

/** The runs and calls lost in the range, for all apps together. The timeline can't be asked for that alone, so this asks
 *  for as few rows as it can. */
export const getTimelineLosses = async (since: number | null, signal?: AbortSignal) => {
  const { losses } = await apiFetch<TimelineResponse>(
    buildUrl("/timeline", { since, include: ["run", "write"], limit: 1 }),
    { signal },
  );
  return losses;
};

export const getTimelineCounts = (
  appKey: string,
  instanceName: string | undefined,
  since: number | null,
  signal?: AbortSignal,
) =>
  apiFetch<TimelineCounts>(
    buildUrl("/timeline/counts", { app_key: appKey, instance_name: instanceName, since, miss_reason: "filter" }),
    { signal },
  );

/** The most calls, and the most log lines, the server returns for one run. */
const EXECUTION_DETAIL_MAX = 5000;

/** One run's record, its calls to Home Assistant and what it logged. `author: "all"` adds Hassette's quiet lines. */
export const getExecutionDetail = (executionId: string, signal?: AbortSignal, author?: "all") =>
  apiFetch<ExecutionDetail>(
    buildUrl(`/executions/${encodeURIComponent(executionId)}`, { limit: EXECUTION_DETAIL_MAX, author }),
    { signal },
  );

/** One of the failures identical to a run's, the `nth` counted from the oldest as 1. */
export const getFailureRepeat = (executionId: string, nth: number, since: number | null, signal?: AbortSignal) =>
  apiFetch<FailureRepeat>(buildUrl(`/executions/${encodeURIComponent(executionId)}/repeats`, { nth, since }), {
    signal,
  });

/** Debug logging for every instance of an app, or for one. */
export const setDebugCapture = (appKey: string, instanceName: string | undefined, enabled: boolean) => {
  const body: components["schemas"]["DebugCaptureRequest"] = { enabled };
  const path =
    instanceName === undefined
      ? `${appPath(appKey)}/debug`
      : `${appPath(appKey)}/instances/${encodeURIComponent(instanceName)}/debug`;
  return apiPut<components["schemas"]["DebugCaptureResponse"]>(path, body);
};

/** Whether the server has its account. The only one of these that a signed-out browser may ask. */
export const getAuthStatus = () => apiFetch<AuthStatus>("/auth/status");
export const createAccount = (body: components["schemas"]["SetupRequest"]) => apiPost("/auth/setup", body);
export const signIn = (body: components["schemas"]["SessionRequest"]) => apiPost("/auth/session", body);
export const signOut = () => apiDelete("/auth/session");
export const getAccount = () => apiFetch<Account>("/auth/account");
export const changePassword = (body: components["schemas"]["PasswordChangeRequest"]) =>
  apiPut("/auth/account/password", body);
export const getApiTokens = () => apiFetch<ApiToken[]>("/auth/tokens");
export const createApiToken = (name: string) => apiPost<CreatedToken>("/auth/tokens", { name });
export const revokeApiToken = (id: number) => apiDelete(`/auth/tokens/${id}`);
/** Gives Home Assistant a new token for the add-on, then revokes the old one. */
export const replaceAddonToken = () => apiPost("/auth/addon-token/replace");
