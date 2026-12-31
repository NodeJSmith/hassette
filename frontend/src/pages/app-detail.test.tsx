import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { Router, useRoute } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import type { AppManifest, ListenerData, TimelineEntry } from "../api/endpoints";
import { createQueryClient } from "../lib/query-client";
import { useAppStore } from "../state/store";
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
import { createTestQueryClient } from "../test/query-test-utils";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { clockTime } from "../utils/day-time";
import { AppDetailPage } from "./app-detail";
import type { RunEntry } from "./app-detail-activity-model";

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

function run(id: string, ago: number, overrides: Partial<Parameters<typeof createExecution>[1]> = {}): RunEntry {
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
  /** How far back the size limit removed history, in Unix seconds. */
  removedBefore?: number;
  /** What the server says was lost, or null when it couldn't be read. */
  losses?: { name: string; count: number }[] | null;
}

/** Serves the app and its timeline, and records the query of every timeline request. */
function setup({
  manifest,
  listeners = [listener],
  entries = [goodRun, failedRun],
  removedBefore,
  losses = [],
}: Setup = {}) {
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
      return HttpResponse.json({
        entries: found,
        next_cursor: null,
        losses,
        removed_before: removedBefore ?? null,
        heartbeat_interval_seconds: 30,
      });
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
            near_misses: 0,
          },
        ],
        restarts: 0,
      }),
    ),
  );
  return requests;
}

function renderPage(
  path = "/apps/test_app",
  params: Partial<Parameters<typeof AppDetailPage>[0]["params"]> = {},
  queryClient = createTestQueryClient(),
) {
  const location = memoryLocation({ path, record: true });
  const view = renderWithAppState(
    <Router hook={location.hook} searchHook={location.searchHook}>
      <AppDetailPage params={{ key: "test_app", ...params }} />
    </Router>,
    { queryClient, storeOverrides: { restartEpochSeconds: NOW - 3600 } },
  );
  return { ...location, view };
}

const activityRuns = () => screen.getAllByTestId("activity-run");

describe("AppDetailPage", () => {
  it("gives a newly picked instance its own buttons while another one reloads", async () => {
    setup({ manifest: twoInstances });
    server.use(http.post("/api/apps/:app_key/instances/:instance/reload", () => new Promise(() => {})));
    const location = renderPage("/apps/test_app?instance=inst_0");
    const user = userEvent.setup();

    await user.click(await screen.findByTestId("btn-reload-test_app-inst_0"));
    expect(screen.getByTestId("btn-reload-test_app-inst_0").textContent).toBe("Reloading…");

    act(() => location.navigate("/apps/test_app?instance=inst_1"));
    expect((await screen.findByTestId("btn-reload-test_app-inst_1")).textContent).toBe("Reload");
  });

  it.each([
    ["", "/apps"],
    ["status=problems&search=porch", "/apps?status=problems&search=porch"],
    // The top bar has the time range picked since.
    ["status=problems&window=24h", "/apps?status=problems"],
  ])("links back to Apps as it was last shown: %s", async (appsQuery, href) => {
    setup();
    renderPage();
    act(() => useAppStore.setState({ appsQuery }));
    expect((await screen.findByRole("link", { name: "Apps" })).getAttribute("href")).toBe(href);
  });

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

  it.each([
    { left: "nothing", entries: [] },
    { left: "a run", entries: [goodRun] },
  ])("says the size limit removed older history when $left is left", async ({ entries }) => {
    setup({ entries, removedBefore: NOW - 3600 });
    renderPage();
    const activity = await screen.findByTestId("activity");
    expect(await within(activity).findAllByText(/^History before .+ was removed to stay under the size/)).toHaveLength(
      1,
    );
    expect(screen.queryByText(/Nothing ran/)).toBeNull();
    expect(screen.getByTestId("headline").textContent).toContain("No failures since ");
  });

  it.each([
    { case: "can't be read", losses: null, note: "couldn’t check" },
    { case: "were lost", losses: [{ name: "Runs not saved", count: 3 }], note: "Some history was lost" },
  ])("doesn't say nothing ran when records $case", async ({ losses, note }) => {
    setup({ entries: [], losses, listeners: [{ ...listener, total_invocations: 0, last_invoked_at: null }] });
    renderPage();
    const activity = await screen.findByTestId("activity");
    expect(await within(activity).findByText("No runs found in this time range.")).toBeTruthy();
    expect(within(activity).getByTestId("activity-losses").textContent).toContain(note);
    expect(await screen.findByText("No runs found")).toBeTruthy();
    expect(screen.queryByText(/Nothing ran/)).toBeNull();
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

    await userEvent.click(await screen.findByRole("button", { name: "on_motion" }));

    expect(screen.getByTestId("handler-details")).toBeDefined();
    await waitFor(() =>
      expect(requests.some((q) => q.get("handler") === "app.App.on_motion" && q.get("routine") === "true")).toBe(true),
    );
  });

  it("counts routine runs it leaves out, and lists them by picking the handler", async () => {
    const requests = setup();
    renderPage();

    expect((await screen.findByTestId("hidden-runs")).textContent).toBe("143 successful on_motion runs hidden. Show");
    await userEvent.click(screen.getByRole("button", { name: "Show on_motion runs" }));

    await waitFor(() => expect(requests.some((q) => q.get("handler") === "app.App.on_motion")).toBe(true));
    expect(requests.find((q) => q.get("include") === "run" && q.has("cursor"))).toBeUndefined();
  });

  it("says in the table what each handler's newest run called", async () => {
    setup({ entries: [goodRun] });
    server.use(http.get("/api/telemetry/app/:app_key/last-runs", () => HttpResponse.json([goodRun.run])));
    renderPage();

    const row = await screen.findByTestId("handler-line-on_motion");
    await waitFor(() => expect(row.textContent).toContain("Called light.turn_on on light.hall"));
  });

  it("gives the time of the run whose calls it shows, not of a later skipped one", async () => {
    setup({ entries: [goodRun], listeners: [{ ...listener, last_invoked_at: goodRun.ts + 7200 }] });
    server.use(http.get("/api/telemetry/app/:app_key/last-runs", () => HttpResponse.json([goodRun.run])));
    renderPage();

    const row = await screen.findByTestId("handler-line-on_motion");
    await waitFor(() => expect(row.textContent).toContain(clockTime(goodRun.run.execution.execution_start_ts)));
  });

  it("says in the table how many runs failed, rather than what they called", async () => {
    setup({ listeners: [{ ...listener, failed: 2 }] });
    renderPage();

    const row = await screen.findByTestId("handler-line-on_motion");
    expect(row.textContent).toContain("2 runs failed");
    expect(row.textContent).not.toContain("Called");
    await waitFor(() => expect(screen.getByTestId("headline").textContent).toContain("Both runs failed."));
  });

  describe("a failure that repeated", () => {
    const latest = failedRun;
    const folded = { ...latest, repeats: { count: 77, first_ts: NOW - 3000 } };

    /** Serves the `nth` failure asked for, each with a call of its own, and records what was asked. */
    function serveRepeats() {
      const asked: string[] = [];
      server.use(
        http.get("/api/executions/:execution_id/repeats", ({ request, params }) => {
          const nth = Number(new URL(request.url).searchParams.get("nth"));
          asked.push(`${String(params.execution_id)} ${nth}`);
          const calls = [createApiWrite({ operation: `light.call_${nth}` })];
          return HttpResponse.json({ entry: { ...latest, run: { ...latest.run, calls } }, nth, count: 77 });
        }),
      );
      return asked;
    }

    it("is one row that opens on the latest, and steps to any other", async () => {
      setup({ entries: [folded] });
      const asked = serveRepeats();
      renderPage();

      await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 77 of 77"));
      expect(activityRuns()).toHaveLength(1);
      expect(activityRuns()[0].textContent).toContain("on_motion failed 77 times");

      await userEvent.click(screen.getByRole("button", { name: "Previous" }));
      await waitFor(() => expect(screen.getByTestId("opened-run").textContent).toContain("light.call_76"));
      expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 76 of 77");

      await userEvent.click(screen.getByRole("button", { name: "First" }));
      await waitFor(() => expect(screen.getByTestId("opened-run").textContent).toContain("light.call_1"));
      await userEvent.click(screen.getByRole("button", { name: "Latest" }));
      expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 77 of 77");
      expect(asked.map((call) => call.split(" ")[1])).toEqual(["76", "1"]);
    });

    it("goes back to the latest when the time range changes", async () => {
      setup({ entries: [folded] });
      serveRepeats();
      renderPage();
      await userEvent.click(await screen.findByRole("button", { name: "First" }));
      await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 77"));

      act(() => useAppStore.setState({ timePreset: "7d" }));

      await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 77 of 77"));
    });

    it("steps from the failure asked for, even before it's loaded", async () => {
      setup({ entries: [folded] });
      const asked = serveRepeats();
      renderPage();
      const previous = await screen.findByRole("button", { name: "Previous" });

      fireEvent.click(previous);
      fireEvent.click(previous);

      await waitFor(() => expect(asked.map((call) => call.split(" ")[1])).toContain("75"));
    });

    it("says its call count is the latest's", async () => {
      setup({ entries: [folded] });
      renderPage();

      await waitFor(() => expect(activityRuns()[0].textContent).toContain("The latest made"));
    });

    it("asks for nothing past either end", async () => {
      setup({ entries: [folded] });
      const asked = serveRepeats();
      renderPage();

      const next = await screen.findByRole("button", { name: "Next" });
      expect(next.getAttribute("aria-disabled")).toBe("true");
      await userEvent.click(next);
      expect(asked).toEqual([]);
    });
  });

  describe("while someone reads the failure that opened by itself", () => {
    const other = run("00000000-0000-7000-8000-000000000003", 5, { status: "error", error_message: "Boom" });
    const openRun = () => activityRuns().filter((row) => within(row).queryByTestId("opened-run"));

    async function openPage() {
      const client = createTestQueryClient();
      setup();
      renderPage(undefined, undefined, client);
      await waitFor(() => expect(openRun()).toHaveLength(1));
      return client;
    }

    it("keeps it open when another failure takes over the headline", async () => {
      const client = await openPage();

      setup({ entries: [other, goodRun, failedRun] });
      await act(() => client.invalidateQueries());

      await waitFor(() => expect(screen.getByTestId("headline").textContent).toContain("Boom"));
      expect(activityRuns()).toHaveLength(3);
      expect(openRun()).toEqual([activityRuns()[2]]);
    });

    it("keeps listing it when newer runs push it off the list", async () => {
      const client = await openPage();

      setup({ entries: [other, goodRun] });
      await act(() => client.invalidateQueries());

      await waitFor(() => expect(screen.getByTestId("headline").textContent).toContain("Boom"));
      expect(openRun()).toEqual([activityRuns()[2]]);
    });

    it("keeps showing that run when it's the one that fails again", async () => {
      const client = await openPage();
      const again = {
        ...run("00000000-0000-7000-8000-000000000004", 5, {
          status: "error",
          error_type: "KeyError",
          error_message: "lamp",
        }),
        repeats: { count: 2, first_ts: NOW - 120 },
      };

      setup({ entries: [again, goodRun] });
      server.use(
        http.get("/api/executions/:execution_id/repeats", () =>
          HttpResponse.json({ entry: failedRun, nth: 1, count: 2 }),
        ),
      );
      await act(() => client.invalidateQueries());

      await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 2"));
      expect(openRun()).toHaveLength(1);
    });

    it("keeps the run they stepped to when its row moves to another day", async () => {
      const yesterday = run("00000000-0000-7000-8000-000000000005", 86_400, { status: "error", error_message: "Boom" });
      const folded = (entry: RunEntry, count: number) => ({ ...entry, repeats: { count, first_ts: NOW - 90_000 } });
      const client = createTestQueryClient();
      setup({ entries: [folded(yesterday, 2)] });
      const older = { ...yesterday, ts: NOW - 90_000 };
      server.use(
        http.get("/api/executions/:execution_id/repeats", () => HttpResponse.json({ entry: older, nth: 1, count: 3 })),
      );
      renderPage(undefined, undefined, client);
      await userEvent.click(await screen.findByRole("button", { name: "Previous" }));
      await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 3"));

      setup({ entries: [folded(other, 3)] });
      await act(() => client.invalidateQueries());

      await waitFor(() => expect(activityRuns()[0].textContent).toContain("failed 3 times"));
      expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 1 of 3");
    });

    it("opens on the newest one after coming back to the page", async () => {
      const client = createQueryClient();
      setup();
      const first = renderPage(undefined, undefined, client);
      await waitFor(() => expect(openRun()).toHaveLength(1));
      first.view.unmount();

      const again = run("00000000-0000-7000-8000-000000000004", 5, {
        status: "error",
        error_type: "KeyError",
        error_message: "lamp",
      });
      setup({ entries: [{ ...again, repeats: { count: 2, first_ts: NOW - 120 } }, goodRun] });
      await client.invalidateQueries();
      renderPage(undefined, undefined, client);

      await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Failure 2 of 2"));
    });

    it("opens the newest one when the time range changes", async () => {
      await openPage();

      setup({ entries: [other, goodRun, failedRun] });
      act(() => useAppStore.setState({ timePreset: "7d" }));

      await waitFor(() => expect(openRun()).toEqual([activityRuns()[0]]));
    });
  });

  it("starts over on another app, rather than keeping the run open from the last one", async () => {
    const boom = run("00000000-0000-7000-8000-000000000009", 30, { status: "error", error_message: "Boom" });
    const others = { ...boom, app_key: "other_app" };
    setup();
    server.use(
      http.get("/api/timeline", ({ request }) => {
        const entries = new URL(request.url).searchParams.get("app_key") === "other_app" ? [others] : [failedRun];
        return HttpResponse.json({ entries, next_cursor: null, live_losses: {}, heartbeat_interval_seconds: 30 });
      }),
    );
    function AnyApp() {
      const [, params] = useRoute("/apps/:key");
      return <AppDetailPage params={{ key: params?.key ?? "" }} />;
    }
    const location = memoryLocation({ path: "/apps/other_app" });
    renderWithAppState(
      <Router hook={location.hook} searchHook={location.searchHook}>
        <AnyApp />
      </Router>,
      { queryClient: createQueryClient(), storeOverrides: { restartEpochSeconds: NOW - 3600 } },
    );
    const onlyRun = async (error: string) => {
      await waitFor(() => expect(screen.getByTestId("opened-run").textContent).toContain(error));
      expect(activityRuns()).toHaveLength(1);
    };
    await onlyRun("Boom");
    act(() => location.navigate("/apps/test_app"));
    expect(screen.queryByText(/Boom/)).toBeNull();
    await onlyRun("lamp");

    // Both are loaded by now, so nothing but the app changes.
    act(() => location.navigate("/apps/other_app"));

    await onlyRun("Boom");
  });

  describe("rows the reader opened", () => {
    const openRows = () => activityRuns().map((row) => within(row).queryByTestId("opened-run") !== null);

    async function openBoth() {
      const client = createTestQueryClient();
      setup();
      renderPage(undefined, undefined, client);
      await waitFor(() => expect(openRows()).toEqual([false, true]));
      await userEvent.click(within(activityRuns()[0]).getByRole("button", { expanded: false }));
      expect(openRows()).toEqual([true, true]);
      return client;
    }

    it("stay open in another time range, and no other one opens", async () => {
      await openBoth();
      const newest = run("00000000-0000-7000-8000-000000000003", 5, { status: "error", error_message: "Boom" });

      setup({ entries: [newest, goodRun, failedRun] });
      act(() => useAppStore.setState({ timePreset: "7d" }));

      await waitFor(() => expect(openRows()).toEqual([false, true, true]));
    });

    it("step through their own runs, not each other's", async () => {
      setup({ entries: [run("newer", 60), run("older", 62), failedRun] });
      renderPage();
      await waitFor(() => expect(openRows()).toEqual([false, true]));
      const [quick, failure] = activityRuns();
      await userEvent.click(within(quick).getByRole("button", { expanded: false }));

      await userEvent.click(within(quick).getByRole("button", { name: "Previous" }));

      expect(within(quick).getByTestId("repeat-position").textContent).toContain("Run 1 of 2");
      expect(within(failure).getByTestId("opened-run").textContent).toContain("lamp");
    });

    it("leave the rest alone when one is no longer listed", async () => {
      const client = await openBoth();

      setup({ entries: [failedRun] });
      await act(() => client.invalidateQueries());

      await waitFor(() => expect(openRows()).toEqual([true]));
    });
  });

  it("says so when the app can't be read", async () => {
    setup();
    server.use(http.get("/api/apps/:app_key", () => HttpResponse.json({ detail: "no such app" }, { status: 404 })));
    renderPage();

    expect((await screen.findByRole("alert")).textContent).toContain("no such app");
  });

  it("says in the table when what each handler called can't be read", async () => {
    setup({ entries: [goodRun] });
    server.use(
      http.get("/api/telemetry/app/:app_key/last-runs", () => HttpResponse.json({ detail: "locked" }, { status: 503 })),
    );
    renderPage();

    const row = await screen.findByTestId("handler-line-on_motion");
    await waitFor(() => expect(row.textContent).toContain("Couldn't read the runs"));
  });

  it("opens quick repeats one at a time, the latest first", async () => {
    setup({ entries: [run("newer", 60), run("older", 62)] });
    renderPage();
    await userEvent.click(await waitFor(() => within(activityRuns()[0]).getByRole("button", { expanded: false })));

    expect(screen.getByTestId("repeat-position").textContent).toContain("Run 2 of 2");
    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(screen.getByTestId("repeat-position").textContent).toContain("Run 1 of 2");
    expect(screen.getAllByTestId("opened-run")).toHaveLength(1);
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

  it("opens a linked run rather than the quick repeat after it", async () => {
    const linked = run("older", 62);
    setup({ entries: [run("newer", 60), linked] });
    server.use(
      http.get("/api/executions/:execution_id", () =>
        HttpResponse.json({
          execution: linked.run.execution,
          api_writes: linked.run.calls,
          api_writes_truncated: false,
          logs: [],
          logs_truncated: false,
          retention_expired: false,
        }),
      ),
    );
    renderPage("/apps/test_app/handlers/listener/7/exec/older", { handler: "listener/7", execId: "older" });

    await waitFor(() => expect(screen.getByTestId("repeat-position").textContent).toContain("Run 1 of 2"));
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
    await waitFor(() => expect(activityRuns()[0].textContent).toContain("inst_0"));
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
      expect(buttons.map((button) => button.textContent)).toEqual(["Start 2 not running", "Reload 2 of 3", "Stop all"]);
      expect(screen.getByTestId("btn-debug-capture").textContent).toBe("Capture debug logs for all");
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

  it("keeps what's loaded when a refresh fails", async () => {
    const client = createTestQueryClient();
    setup();
    renderPage(undefined, undefined, client);
    await waitFor(() => expect(screen.getAllByTestId("opened-run")).toHaveLength(1));

    const broken = () => HttpResponse.json({ detail: "database is locked" }, { status: 503 });
    server.use(http.get("/api/telemetry/app/:app_key/listeners", broken), http.get("/api/timeline", broken));
    await act(() => client.invalidateQueries());

    expect((await screen.findByTestId("app-refresh-error")).textContent).toContain("database is locked");
    expect(await screen.findByTestId("activity-error")).toBeDefined();
    expect(screen.getAllByTestId("opened-run")).toHaveLength(1);
    expect(screen.getByTestId("headline").textContent).toContain("on_motion failed");
  });

  it("no longer says nothing failed once it can't check", async () => {
    const client = createTestQueryClient();
    setup({ entries: [goodRun] });
    renderPage(undefined, undefined, client);
    await waitFor(() => expect(screen.getByTestId("headline").textContent).toContain("No failures"));

    server.use(http.get("/api/timeline", () => HttpResponse.json({ detail: "locked" }, { status: 503 })));
    await act(() => client.invalidateQueries());

    await waitFor(() => expect(screen.getByTestId("headline").textContent).toContain("Couldn't check for failures."));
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
