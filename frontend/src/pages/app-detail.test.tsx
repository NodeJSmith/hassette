import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import type { AppManifest, ListenerData, TimelineEntry } from "../api/endpoints";
import {
  createApiWrite,
  createAppRun,
  createAppSummary,
  createExecution,
  createInstance,
  createJob,
  createListener,
  createLogEntry,
} from "../test/factories";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { AppDetailPage } from "./app-detail";

vi.mock("../components/app-detail/config-tab", () => ({
  ConfigTab: ({ instanceName }: { instanceName?: string }) => <div data-testid="config-tab">{instanceName}</div>,
}));

const NOW = Date.now() / 1000;

const twoInstances = createAppSummary({
  instance_count: 2,
  instances: [createInstance({ instance_name: "inst_0" }), createInstance({ instance_name: "inst_1" })],
});

const listener = createListener({
  listener_id: 7,
  topic: "hass.event.state_changed.binary_sensor.motion",
  handler_method: "app.App.on_motion",
  filters: [],
  total_invocations: 2,
  last_invoked_at: NOW - 60,
});

function run(id: string, ago: number, overrides: Partial<Parameters<typeof createExecution>[1]> = {}): TimelineEntry {
  return {
    type: "run",
    ts: NOW - ago,
    app_key: "test_app",
    instance_name: "inst_0",
    run: createAppRun({
      execution: createExecution("handler", {
        execution_id: id,
        listener_id: 7,
        execution_start_ts: NOW - ago,
        ...overrides,
      }),
      handler: { kind: "handler", id: 7, name: "motion", handler_method: "app.App.on_motion" },
      calls: [createApiWrite({ operation: "light.turn_on", target: { entity_id: ["light.hall"] } })],
      call_count: 1,
    }),
  };
}

const failedRun = run("00000000-0000-7000-8000-000000000001", 120, {
  status: "error",
  error_type: "KeyError",
  error_message: "lamp",
});
const goodRun = run("00000000-0000-7000-8000-000000000002", 60);

interface Setup {
  manifest?: AppManifest;
  listeners?: ListenerData[];
  entries?: TimelineEntry[];
}

/** Serves the app and its timeline, and records the query of every timeline request. */
function setup({ manifest, listeners = [listener], entries = [goodRun, failedRun] }: Setup = {}) {
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("/api/apps/:app_key", () => HttpResponse.json(manifest ?? createAppSummary({ instance_count: 1 }))),
    http.get("/api/telemetry/app/:app_key/listeners", () => HttpResponse.json(listeners)),
    http.get("/api/telemetry/app/:app_key/jobs", () => HttpResponse.json([])),
    http.get("/api/timeline", ({ request }) => {
      const query = new URL(request.url).searchParams;
      requests.push(query);
      const show = query.getAll("show");
      let found = entries;
      if (show.includes("failed"))
        found = entries.filter((e) => e.type === "run" && e.run.execution.status === "error");
      else if (show.includes("refused")) found = [];
      return HttpResponse.json({ entries: found, next_cursor: null, live_losses: {}, heartbeat_interval_seconds: 30 });
    }),
    http.get("/api/timeline/counts", () =>
      HttpResponse.json({
        handlers: [
          {
            app_key: "test_app",
            handler_method: "app.App.on_motion",
            kind: "handler",
            runs: 145,
            routine: 143,
            failed: 1,
            timed_out: 0,
            refused: 0,
            called: 2,
            no_calls: 0,
            cancelled: 0,
            filtered: 0,
          },
        ],
        restarts: 0,
      }),
    ),
  );
  return requests;
}

function renderPage(path = "/apps/test_app", params: Partial<Parameters<typeof AppDetailPage>[0]["params"]> = {}) {
  const location = memoryLocation({ path, record: true });
  renderWithAppState(
    <Router hook={location.hook} searchHook={location.searchHook}>
      <AppDetailPage params={{ key: "test_app", ...params }} />
    </Router>,
    { storeOverrides: { restartEpochSeconds: NOW - 3600 } },
  );
  return location;
}

const activityRuns = () => screen.getAllByTestId("activity-run");

describe("AppDetailPage", () => {
  it("leads with the latest failed run and opens it", async () => {
    setup();
    renderPage();

    await waitFor(() => expect(screen.getByTestId("headline").textContent).toContain("on_motion failed"));
    await waitFor(() => expect(screen.getAllByTestId("opened-run")).toHaveLength(1));
    expect(within(activityRuns()[1]).getByTestId("opened-run").textContent).toContain("light.turn_on");
  });

  it("opens nothing and reports no failures when every run succeeded", async () => {
    setup({ entries: [goodRun] });
    renderPage();

    await waitFor(() => expect(screen.getByTestId("headline").textContent).toContain("No failures"));
    expect(screen.queryByTestId("opened-run")).toBeNull();
  });

  it("shows the latest failure's traceback under the headline", async () => {
    const entry = run("00000000-0000-7000-8000-000000000003", 90, {
      status: "error",
      error_type: "KeyError",
      error_traceback: "Traceback (most recent call last):\nKeyError: 'lamp'",
    });
    setup({ entries: [entry] });
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Show traceback" }));
    expect(screen.getByRole("button", { name: "Hide traceback" })).toBeDefined();
  });

  it("says so when an app has no handlers, and lists what else happened", async () => {
    setup({
      listeners: [],
      entries: [
        { type: "session_start", ts: NOW - 300, session_id: 2, previous_stopped_at: NOW - 900, down_seconds: 600 },
      ],
    });
    renderPage();
    expect(await screen.findByText("No handlers or scheduled jobs")).toBeDefined();
    expect(await screen.findByText("Hassette restarted")).toBeDefined();
    expect(within(screen.getByTestId("activity")).queryByTestId("nothing-matches")).toBeNull();
  });

  it("opens and closes a run in place", async () => {
    setup({ entries: [goodRun] });
    renderPage();
    const toggle = await waitFor(() => within(activityRuns()[0]).getByRole("button", { expanded: false }));

    await userEvent.click(toggle);
    expect(screen.getByTestId("opened-run")).toBeDefined();
    await userEvent.click(within(activityRuns()[0]).getByRole("button", { expanded: true }));
    expect(screen.queryByTestId("opened-run")).toBeNull();
  });

  it("filters Activity to a handler picked from its line, and shows its details", async () => {
    const requests = setup();
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: /on_motion\s*When/ }));

    expect(screen.getByTestId("handler-details")).toBeDefined();
    await waitFor(() =>
      expect(requests.some((q) => q.get("handler") === "app.App.on_motion" && q.get("routine") === "true")).toBe(true),
    );
  });

  it("counts routine runs it leaves out, and lists them by picking the handler", async () => {
    const requests = setup();
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: /143 of\s*on_motion/ }));

    await waitFor(() => expect(requests.some((q) => q.get("handler") === "app.App.on_motion")).toBe(true));
    expect(requests.find((q) => q.get("include") === "run" && q.has("cursor"))).toBeUndefined();
  });

  it("rewrites a handler link to the app's page with that handler picked", async () => {
    setup();
    const location = renderPage("/apps/test_app/handlers/listener/7", { handler: "listener/7" });

    await waitFor(() =>
      expect(location.history[location.history.length - 1]).toBe("/apps/test_app?handler=app.App.on_motion"),
    );
  });

  it.each(["overview", "handlers"])("sends the old %s tab's address to the app's page", async (tab) => {
    setup();
    const location = renderPage(`/apps/test_app/${tab}`);

    await waitFor(() => expect(location.history[location.history.length - 1]).toBe("/apps/test_app"));
  });

  it("lists and opens a linked run the list leaves out", async () => {
    setup({ entries: [] });
    server.use(
      http.get("/api/executions/:execution_id", () =>
        HttpResponse.json({
          execution: createExecution("handler", { execution_id: "linked", listener_id: 7 }),
          api_writes: [],
          api_writes_truncated: false,
          logs: [],
          logs_truncated: false,
          retention_expired: false,
        }),
      ),
    );
    renderPage("/apps/test_app/handlers/listener/7/exec/linked", { handler: "listener/7", execId: "linked" });

    await waitFor(() => expect(screen.getByTestId("opened-run")).toBeDefined());
  });

  it("shows a run's logged call stack under its line", async () => {
    setup({ entries: [] });
    server.use(
      http.get("/api/executions/:execution_id", () =>
        HttpResponse.json({
          execution: createExecution("handler", { execution_id: "linked", listener_id: 7 }),
          api_writes: [],
          api_writes_truncated: false,
          logs: [createLogEntry({ message: "where am I", stack: "the call stack" })],
          logs_truncated: false,
          retention_expired: false,
        }),
      ),
    );
    renderPage("/apps/test_app/handlers/listener/7/exec/linked", { handler: "listener/7", execId: "linked" });

    await waitFor(() =>
      expect(screen.getByTestId("opened-run").querySelector("pre")?.textContent).toBe("the call stack"),
    );
  });

  it("says when a linked run is no longer recorded", async () => {
    setup();
    renderPage("/apps/test_app/handlers/listener/7/exec/gone", { handler: "listener/7", execId: "gone" });

    expect(await screen.findByTestId("run-gone")).toBeDefined();
  });

  it("offers one instance or all of them, and names the instance on each run", async () => {
    setup({ manifest: twoInstances });
    renderPage();

    expect(await screen.findByTestId("instance-picker")).toBeDefined();
    await waitFor(() => expect(activityRuns()[0].textContent).toContain("inst_0."));
  });

  describe("a scheduled job's line", () => {
    const manifest = twoInstances;
    const job = createJob({ job_id: 1, job_name: "poll", human_description: "someone is home" });

    async function openJob(response: Response) {
      setup({ manifest, listeners: [] });
      const triggered: string[] = [];
      server.use(
        http.get("/api/telemetry/app/:app_key/jobs", () =>
          HttpResponse.json([job, { ...job, job_id: 2, instance_name: "inst_1" }]),
        ),
        http.post("/api/scheduler/jobs/:job_id/trigger", ({ params }) => {
          triggered.push(String(params.job_id));
          return response.clone();
        }),
      );
      renderPage();
      const line = await screen.findByTestId("handler-line-run_task");
      await userEvent.click(within(line).getByRole("button", { expanded: false }));
      return triggered;
    }

    it("runs it on the instance its button names", async () => {
      const triggered = await openJob(HttpResponse.json({ job_id: 2 }, { status: 202 }) as Response);

      expect(screen.getByTestId("handler-details").textContent).toContain("Runs only if someone is home");
      expect(screen.getByTestId("run-now-2").textContent).toBe("Run now on inst_1");
      await userEvent.click(screen.getByTestId("run-now-2"));

      await waitFor(() => expect(triggered).toEqual(["2"]));
    });

    it("says why a run couldn't be started", async () => {
      await openJob(HttpResponse.json({ detail: "the app is stopped" }, { status: 409 }) as Response);

      await userEvent.click(screen.getByTestId("run-now-1"));

      expect((await screen.findByRole("alert")).textContent).toContain("the app is stopped");
    });
  });

  it("moves between tabs with the arrow keys, keeping the picked instance", async () => {
    setup({ manifest: twoInstances });
    const location = renderPage("/apps/test_app?instance=inst_1");
    const activity = await screen.findByRole("tab", { name: "Activity" });

    activity.focus();
    await userEvent.keyboard("{ArrowRight}");

    expect(location.history[location.history.length - 1]).toBe("/apps/test_app/logs?instance=inst_1");
  });

  it("asks for only the picked instance's lines on the Logs tab", async () => {
    setup({ manifest: twoInstances });
    const asked: (string | null)[] = [];
    server.use(
      http.get("/api/logs", ({ request }) => {
        asked.push(new URL(request.url).searchParams.get("instance_name"));
        return HttpResponse.json({ entries: [], next_cursor: null, snapshot_id: 0 });
      }),
    );
    renderPage("/apps/test_app/logs?instance=inst_1", { tab: "logs" });

    await waitFor(() => expect(asked).toContain("inst_1"));
    expect(asked.every((name) => name === "inst_1")).toBe(true);
  });

  it("shows only the picked instance's settings on the Config tab", async () => {
    setup({ manifest: twoInstances });
    renderPage("/apps/test_app/config?instance=inst_1", { tab: "config" });

    expect((await screen.findByTestId("config-tab")).textContent).toBe("inst_1");
  });

  describe("with three instances in mixed states", () => {
    const manifest = createAppSummary({
      app_key: "test_app",
      instance_count: 3,
      status: "degraded",
      instances: [
        createInstance({ instance_name: "kitchen", status: "stopped" }),
        createInstance({ instance_name: "hall", debug_capture: true }),
        createInstance({ instance_name: "porch", status: "failed", error_message: "boom" }),
      ],
    });
    const status = () => screen.getByTestId("app-status").textContent;

    it("says which are in what state, and the scope of each action", async () => {
      setup({ manifest });
      renderPage();

      await screen.findByTestId("instance-picker");
      expect(status()).toBe("1 of 3 running. kitchen is stopped. porch failed.");
      const buttons = within(screen.getByTestId("action-buttons")).getAllByRole("button");
      expect(buttons.map((button) => button.textContent)).toEqual([
        "Start 2 not running",
        "Reload 2 of 3",
        "Stop all 3",
      ]);
      expect(screen.getByTestId("btn-debug-capture").textContent).toBe("Capture debug logs for all 3");
      expect(screen.getByTestId("debug-partial").textContent).toBe("Already on for hall.");
    });

    it("acts on and describes only the picked one", async () => {
      setup({ manifest });
      renderPage("/apps/test_app?instance=kitchen");

      await screen.findByTestId("instance-picker");
      expect(status()).toBe("Stopped");
      expect(screen.getByRole("button", { name: "Start instance 'kitchen'" })).toBeDefined();
      expect(screen.queryByRole("button", { name: /Reload|Stop/ })).toBeNull();
      expect(screen.queryByTestId("debug-partial")).toBeNull();
    });

    it("turns capture on for the rest rather than off for the one that has it", async () => {
      setup({ manifest });
      const bodies: unknown[] = [];
      server.use(
        http.put("/api/apps/:app_key/debug", async ({ request }) => {
          bodies.push(await request.json());
          return HttpResponse.json({ app_key: "test_app", instances: {} });
        }),
      );
      renderPage();

      await userEvent.click(await screen.findByTestId("btn-debug-capture"));

      await waitFor(() => expect(bodies).toEqual([{ enabled: true }]));
    });
  });

  it("drops an instance that isn't configured", async () => {
    setup();
    const location = renderPage("/apps/test_app?instance=nope");

    await waitFor(() => expect(location.history[location.history.length - 1]).toBe("/apps/test_app"));
  });

  it("keeps the page when the activity can't be read", async () => {
    setup();
    server.use(
      http.get("/api/timeline", () => HttpResponse.json({ detail: "database is unreachable" }, { status: 503 })),
    );
    renderPage();

    expect(await screen.findByTestId("activity-error")).toBeDefined();
    expect(screen.getByTestId("headline").textContent).toContain("Couldn't check for failures.");
    expect(screen.getByTestId("handler-lines")).toBeDefined();
  });

  it.each([
    ["logs", "log-view"],
    ["config", "config-tab"],
  ] as const)("renders the %s tab", async (tab, testId) => {
    setup();
    renderPage(`/apps/test_app/${tab}`, { tab });

    expect(await screen.findByTestId(testId)).toBeDefined();
    expect(screen.getByRole("tab", { name: new RegExp(tab, "i") }).getAttribute("aria-selected")).toBe("true");
  });
});
