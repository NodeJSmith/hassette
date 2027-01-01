import type { CallsRequest } from "@/api/endpoints";

export const queryKeys = {
  authStatus: () => ["auth-status"] as const,
  account: () => ["account"] as const,
  apiTokens: () => ["api-tokens"] as const,
  config: () => ["config"] as const,
  systemStatus: () => ["system-status"] as const,
  telemetryStatus: () => ["telemetry-status"] as const,
  manifests: () => ["manifests"] as const,
  appConfig: (appKey: string) => ["app-config", appKey] as const,
  appConfigs: () => ["app-config"] as const,
  manifest: {
    base: (appKey: string) => ["manifest", appKey] as const,
    prefix: () => ["manifest"] as const,
  },
  /** Every registration ever recorded, whatever the time range. */
  listenersForJump: () => ["jump-listeners"] as const,
  logs: (query: object) => ["logs", query] as const,
  logCounts: (query: object) => ["log-counts", query] as const,
  newLogCounts: Object.assign((query: object) => ["new-log-counts", query] as const, {
    prefix: ["new-log-counts"] as const,
  }),
  jobsForJump: () => ["jump-jobs"] as const,
  calledTargets: (search: string) => ["called-targets", search] as const,
  appGrid: () => ["app-grid"] as const,
  entityNames: () => ["entity-names"] as const,
  targetCalls: {
    base: (request: CallsRequest, limit: number) => ["target-calls", request, limit] as const,
    prefix: () => ["target-calls"] as const,
  },
  executionDetail: (executionId: string, author?: "all") => ["execution-detail", executionId, author ?? null] as const,
  /** `refetchOn` isn't part of the request: a change in it means the answer may have changed. */
  failureRepeat: (repeat: {
    from: string;
    nth: number | null;
    since: number | null;
    refetchOn: { latestId: string | null; total: number };
  }) => ["failure-repeat", repeat] as const,
  timeline: {
    base: (appKey: string, instanceName: string | undefined, filters: readonly unknown[]) =>
      ["timeline", appKey, instanceName ?? null, ...filters] as const,
    prefix: (appKey: string) => ["timeline", appKey] as const,
  },
  timelineLosses: () => ["timeline-losses"] as const,
  timelineCounts: {
    base: (appKey: string, instanceName: string | undefined) =>
      ["timeline-counts", appKey, instanceName ?? null] as const,
    prefix: (appKey: string) => ["timeline-counts", appKey] as const,
  },
  // The instance slot is `null` for every instance, which no instance name can collide with.
  appListeners: {
    base: (appKey: string, instanceName: string | undefined) =>
      ["app-listeners", appKey, instanceName ?? null] as const,
    prefix: (appKey: string) => ["app-listeners", appKey] as const,
    all: () => ["app-listeners"] as const,
  },
  appJobs: {
    base: (appKey: string, instanceName: string | undefined) => ["app-jobs", appKey, instanceName ?? null] as const,
    prefix: (appKey: string) => ["app-jobs", appKey] as const,
    all: () => ["app-jobs"] as const,
  },
  lastRuns: {
    base: (appKey: string, instanceName: string | undefined) => ["last-runs", appKey, instanceName ?? null] as const,
    prefix: (appKey: string) => ["last-runs", appKey] as const,
    all: () => ["last-runs"] as const,
  },
  outages: () => ["outages"] as const,
  diagnosticsDatabase: () => ["diagnostics-database"] as const,
};
