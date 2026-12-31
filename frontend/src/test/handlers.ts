/**
 * Default MSW request handlers for all Hassette API endpoints, plus shared
 * override helpers for common per-test patterns (e.g. `withManifests`).
 *
 * Each default handler returns a minimal, realistic response shape that satisfies
 * the generated TypeScript types. Tests that need different data should use
 * `server.use(http.get(...))` to override individual handlers for that test,
 * or use one of the shared override helpers below.
 */

import { http, HttpResponse } from "msw";
import type { SetupServer } from "msw/node";

import type { components } from "../api/generated-types";
import { createSystemConfig } from "./config-fixtures";
import {
  createAppHealth,
  createAppList,
  createDiagnosticsHistory,
  createSystemStatus,
  createTelemetryStatus,
  ZERO_STATUS_COUNTS,
} from "./factories";

type SystemStatusResponse = components["schemas"]["SystemStatusResponse"];
type ManifestListResponse = components["schemas"]["AppListResponse"];
type ConfigSchemaResponse = components["schemas"]["ConfigSchemaResponse"];
type ListenerSummary = components["schemas"]["ListenerSummary"];
type JobSummary = components["schemas"]["JobSummary"];
type Execution = components["schemas"]["Execution"];
type AppGridResponse = components["schemas"]["AppGridResponse"];
type TelemetryStatusResponse = components["schemas"]["TelemetryStatusResponse"];
type ActionResponse = components["schemas"]["ActionResponse"];
type ReloadResponse = components["schemas"]["ReloadResponse"];
type ActivityFeedEntry = components["schemas"]["ActivityFeedEntry"];
type AppHealth = components["schemas"]["AppHealth"];
type JobTriggerResponse = components["schemas"]["JobTriggerResponse"];
type BlockingFindingsResponse = components["schemas"]["BlockingFindingsResponse"];
type DiagnosticsHistory = components["schemas"]["DiagnosticsHistoryResponse"];
type CounterHistory = components["schemas"]["CounterHistoryResponse"];
type AppSource = components["schemas"]["AppSource"];
type AppConfigResponse = components["schemas"]["AppConfigResponse"];

/** Installs an MSW handler returning the given manifests for the duration of the test. */
export function withManifests(manifests: components["schemas"]["AppSummary"][], server: SetupServer) {
  const statusCounts = manifests.reduce<Record<string, number>>(
    (counts, manifest) => ({ ...counts, [manifest.status]: (counts[manifest.status] ?? 0) + 1 }),
    ZERO_STATUS_COUNTS,
  );
  server.use(
    http.get("/api/apps", () =>
      HttpResponse.json<ManifestListResponse>(
        createAppList({
          total: manifests.length,
          status_counts: statusCounts,
          apps: manifests,
          only_apps: [],
        }),
      ),
    ),
  );
}

export const handlers = [
  // GET /api/apps
  http.get("/api/apps", () => {
    return HttpResponse.json<ManifestListResponse>(
      createAppList({
        total: 0,
        status_counts: ZERO_STATUS_COUNTS,
        apps: [],
      }),
    );
  }),

  // POST /api/apps/:app_key/start
  http.post("/api/apps/:app_key/start", ({ params }) => {
    return HttpResponse.json<ActionResponse>({
      app_key: String(params["app_key"]),
      action: "start",
      instance_name: null,
      outcomes: [],
    });
  }),

  // POST /api/apps/:app_key/stop
  http.post("/api/apps/:app_key/stop", ({ params }) => {
    return HttpResponse.json<ActionResponse>({
      app_key: String(params["app_key"]),
      action: "stop",
      instance_name: null,
      outcomes: [],
    });
  }),

  // POST /api/apps/reload
  http.post("/api/apps/reload", () => {
    return HttpResponse.json<ReloadResponse>({ apps: [], counts: { succeeded: 0, failed: 0, refused: 0 } });
  }),

  // POST /api/apps/:app_key/reload
  http.post("/api/apps/:app_key/reload", ({ params }) => {
    return HttpResponse.json<ActionResponse>({
      app_key: String(params["app_key"]),
      action: "reload",
      instance_name: null,
      outcomes: [],
    });
  }),

  // GET /api/telemetry/app/:app_key/listeners
  http.get("/api/telemetry/app/:app_key/listeners", () => {
    return HttpResponse.json<ListenerSummary[]>([]);
  }),

  // GET /api/telemetry/app/:app_key/jobs
  http.get("/api/telemetry/app/:app_key/jobs", () => {
    return HttpResponse.json<JobSummary[]>([]);
  }),

  http.get("/api/telemetry/app/:app_key/last-runs", () => HttpResponse.json<components["schemas"]["AppRun"][]>([])),

  // GET /api/telemetry/app/:app_key/health
  http.get("/api/telemetry/app/:app_key/health", () => {
    return HttpResponse.json<AppHealth>(createAppHealth());
  }),

  // GET /api/telemetry/app/:app_key/activity
  http.get("/api/telemetry/app/:app_key/activity", () => {
    return HttpResponse.json<ActivityFeedEntry[]>([]);
  }),

  // GET /api/telemetry/app/:app_key/blocking
  http.get("/api/telemetry/app/:app_key/blocking", () => {
    return HttpResponse.json<BlockingFindingsResponse>({ findings: [], truncated: false });
  }),

  // GET /api/diagnostics/history
  http.get("/api/diagnostics/history", () => HttpResponse.json<DiagnosticsHistory>(createDiagnosticsHistory())),

  // GET /api/diagnostics/counters
  http.get("/api/diagnostics/counters", () => HttpResponse.json<CounterHistory>({ counters: [], slices: [] })),

  // GET /api/telemetry/listener/:listener_id/executions
  http.get("/api/telemetry/listener/:listener_id/executions", () => {
    return HttpResponse.json<Execution[]>([]);
  }),

  // GET /api/telemetry/job/:job_id/executions
  http.get("/api/telemetry/job/:job_id/executions", () => {
    return HttpResponse.json<Execution[]>([]);
  }),

  // GET /api/scheduler/jobs
  http.get("/api/scheduler/jobs", () => {
    return HttpResponse.json<JobSummary[]>([]);
  }),

  // POST /api/scheduler/jobs/:id/trigger
  http.post("/api/scheduler/jobs/:id/trigger", ({ params }) => {
    return HttpResponse.json<JobTriggerResponse>(
      {
        status: "accepted",
        job_id: Number(params["id"]),
        job_name: "test_job",
      },
      { status: 202 },
    );
  }),

  // GET /api/telemetry/app-grid
  http.get("/api/telemetry/app-grid", () => {
    return HttpResponse.json<AppGridResponse>({ apps: [] });
  }),

  // GET /api/entities/names
  http.get("/api/entities/names", () => {
    return HttpResponse.json({ names: {} });
  }),

  // GET /api/calls
  http.get("/api/calls", () => {
    return HttpResponse.json({ targets: [], calls: [], total: 0 });
  }),

  // GET /api/telemetry/status
  http.get("/api/timeline", () =>
    HttpResponse.json({ entries: [], next_cursor: null, live_losses: {}, heartbeat_interval_seconds: 30 }),
  ),

  http.get("/api/timeline/counts", () => HttpResponse.json({ handlers: [], restarts: 0 })),

  http.get("/api/executions/:execution_id", () =>
    HttpResponse.json({
      execution: null,
      api_writes: [],
      api_writes_truncated: false,
      logs: [],
      logs_truncated: false,
      retention_expired: false,
    }),
  ),

  http.get("/api/telemetry/status", () => {
    return HttpResponse.json<TelemetryStatusResponse>(createTelemetryStatus());
  }),

  // GET /api/logs and /api/logs/counts
  http.get("/api/logs", () => HttpResponse.json({ entries: [], next_cursor: null, snapshot_id: 0 })),
  http.get("/api/logs/counts", () => HttpResponse.json({ groups: [], snapshot_id: 0 })),

  // GET /api/apps/:app_key/source
  http.get("/api/apps/:app_key/source", ({ params }) => {
    return HttpResponse.json<AppSource>({
      app_key: String(params["app_key"]),
      filename: "test_app.py",
      content: "class TestApp:\n    pass\n",
      line_count: 2,
    });
  }),

  // GET /api/apps/:app_key/config
  http.get("/api/apps/:app_key/config", ({ params }) => {
    return HttpResponse.json<AppConfigResponse>({
      app_key: String(params["app_key"]),
      filename: "test_app.py",
      class_name: "TestApp",
      enabled: true,
      autostart: true,
      framework_fields: [],
      instances: [],
    });
  }),

  // GET /api/calls/targets
  http.get("/api/calls/targets", () => {
    return HttpResponse.json([]);
  }),

  // GET /api/bus/listeners
  http.get("/api/bus/listeners", () => {
    return HttpResponse.json<ListenerSummary[]>([]);
  }),

  // GET /api/config
  http.get("/api/config", () => {
    return HttpResponse.json<ConfigSchemaResponse>(createSystemConfig());
  }),

  // GET /api/health
  http.get("/api/health", () => {
    return HttpResponse.json<SystemStatusResponse>(createSystemStatus());
  }),
];
