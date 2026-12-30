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
  createListener,
} from "../test/factories";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { AppDetailPage } from "./app-detail";

vi.mock("../components/app-detail/config-tab", () => ({ ConfigTab: () => <div data-testid="config-tab" /> }));
vi.mock("../components/app-detail/app-logs-panel", () => ({
  AppLogsPanel: () => <div data-testid="app-logs" />,
}));

const NOW = Date.now() / 1000;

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

  it("says when a linked run is no longer recorded", async () => {
    setup();
    renderPage("/apps/test_app/handlers/listener/7/exec/gone", { handler: "listener/7", execId: "gone" });

    expect(await screen.findByTestId("run-gone")).toBeDefined();
  });

  it("offers one instance or all of them, and names the instance on each run", async () => {
    setup({
      manifest: createAppSummary({
        instance_count: 2,
        instances: [createInstance({ instance_name: "inst_0" }), createInstance({ instance_name: "inst_1" })],
      }),
    });
    renderPage();

    expect(await screen.findByTestId("instance-picker")).toBeDefined();
    await waitFor(() => expect(activityRuns()[0].textContent).toContain("inst_0."));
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
    ["logs", "app-logs"],
    ["config", "config-tab"],
  ] as const)("renders the %s tab", async (tab, testId) => {
    setup();
    renderPage(`/apps/test_app/${tab}`, { tab });

    expect(await screen.findByTestId(testId)).toBeDefined();
    expect(screen.getByRole("tab", { name: new RegExp(tab, "i") }).getAttribute("aria-selected")).toBe("true");
  });
});
