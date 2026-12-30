import type { LogAuthorQuery } from "@/api/endpoints";

export const queryKeys = {
  config: () => ["config"] as const,
  systemStatus: () => ["system-status"] as const,
  telemetryStatus: () => ["telemetry-status"] as const,
  manifests: () => ["manifests"] as const,
  manifest: {
    base: (appKey: string) => ["manifest", appKey] as const,
    prefix: () => ["manifest"] as const,
  },
  /** Every registration ever recorded, unlike `allListeners`, which follows the time range. */
  listenersForJump: () => ["jump-listeners"] as const,
  recentLogs: (appKey?: string, executionId?: string | null, author?: LogAuthorQuery) =>
    ["recent-logs", appKey ?? null, executionId ?? null, author ?? null] as const,
  allListeners: () => ["all-listeners"] as const,
  allJobs: () => ["all-jobs"] as const,
  jobsForJump: () => ["jump-jobs"] as const,
  calledDevices: (search: string) => ["called-devices", search] as const,
  appGrid: () => ["app-grid"] as const,
  entityNames: () => ["entity-names"] as const,
  deviceCalls: {
    base: (search: string, limit: number) => ["device-calls", search, limit] as const,
    prefix: () => ["device-calls"] as const,
  },
  executionDetail: (executionId: string) => ["execution-detail", executionId] as const,
  timeline: {
    base: (appKey: string, instanceName: string | undefined, filters: readonly unknown[]) =>
      ["timeline", appKey, instanceName ?? null, ...filters] as const,
    prefix: (appKey: string) => ["timeline", appKey] as const,
  },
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
  },
  appJobs: {
    base: (appKey: string, instanceName: string | undefined) => ["app-jobs", appKey, instanceName ?? null] as const,
    prefix: (appKey: string) => ["app-jobs", appKey] as const,
  },
  unattributedBlocking: () => ["unattributed-blocking"] as const,
};
