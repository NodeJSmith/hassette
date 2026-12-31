import { act, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { queryKeys } from "../lib/query-keys";
import { useAppStore } from "../state/store";
import {
  createApiWrite,
  createAppGridEntry,
  createAppGridResponse,
  createAppRun,
  createConnectionOutage,
  createDiagnosticsHistory,
  createExecution,
  createGridEntryFor,
  createInstance,
  createSystemStatus,
  restartEpochFor,
} from "../test/factories";
import { createWouterMock } from "../test/mock-wouter";
import { createTestQueryClient } from "../test/query-test-utils";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { OUTAGE_MIN_SECONDS, STILL_LOST_REFETCH_MS } from "../utils/outage";
import { AppsPage, FAILED_PART_RETRY_MS, NAMED_PROBLEMS } from "./apps";

// Mutable search string for tests that need to control query params
let mockSearch = "";
const mockNavigate = vi.fn();

vi.mock("wouter", () =>
  createWouterMock({
    useSearch: () => mockSearch,
    useLocation: () => ["/apps", mockNavigate],
  }),
);

vi.mock("../components/shared/spinner", () => ({
  Spinner: () => <div data-testid="spinner" />,
}));

// A known restart epoch ensures useScopedQuery is enabled (the since-restart preset waits for it).
const STATE_WITH_RESTART_EPOCH = { storeOverrides: { restartEpochSeconds: restartEpochFor(120) } };

const APP_GRID_URL = "/api/telemetry/app-grid";

function serveApps(...entries: ReturnType<typeof createAppGridEntry>[]) {
  server.use(http.get(APP_GRID_URL, () => HttpResponse.json(createAppGridResponse(...entries))));
}

const renderPage = () => renderWithAppState(<AppsPage />, STATE_WITH_RESTART_EPOCH);

const actingEntry = createAppGridEntry({
  app: { app_key: "stair_lights", display_name: "Stair lights" },
  activity: {
    last_action: { run: createAppRun({ calls: [createApiWrite()], call_count: 1 }), other_instances: [] },
    newest_run: { run: createAppRun(), other_instances: [] },
  },
});

describe("AppsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockSearch = "";
  });

  it("shows spinner while loading", () => {
    server.use(http.get(APP_GRID_URL, () => new Promise(() => {})));
    const { container } = renderPage();
    expect(container.querySelector("[data-testid='spinner']")).not.toBeNull();
  });

  it("renders app rows without WS-provided restartEpochSeconds (HA unreachable)", async () => {
    // Regression test for design/specs/018-dashboard-without-ha: the apps page must render
    // even when the WS never connects (restartEpochSeconds stays null), not spin forever on the
    // default since-restart preset.
    const urls: string[] = [];
    server.use(
      http.get(APP_GRID_URL, ({ request }) => {
        urls.push(request.url);
        return HttpResponse.json(createAppGridResponse(createGridEntryFor("my_app")));
      }),
    );
    const { findByTestId, getByRole } = renderWithAppState(<AppsPage />);
    expect(await findByTestId("app-row-my_app")).toBeDefined();
    expect(new URL(urls[0]).searchParams.has("since")).toBe(false);
    expect(getByRole("heading", { level: 1 }).textContent).toBe("No apps have problems.");
  });

  it("says what each app did last, using friendly names", async () => {
    server.use(
      http.get("/api/entities/names", () => HttpResponse.json({ names: { "light.stair_ceiling": "Stair ceiling" } })),
    );
    serveApps(actingEntry);
    const { findByText, getByTestId } = renderPage();
    expect(await findByText("Stair ceiling")).toBeDefined();
    const row = getByTestId("app-row-stair_lights");
    expect(row.textContent).toContain("Running");
    expect(row.textContent).toContain("Called light.turn_off on Stair ceiling");
    expect(within(row).getByRole("link", { name: "Stair lights" }).getAttribute("href")).toBe(
      "/apps/stair_lights/handlers/listener/1/exec/run-1",
    );
  });

  it("offers one Reload changed button, beside the unread edits while there are any", async () => {
    let unread = [{ file: "/apps/motion.py", saved_at: 1_800_000_000 }];
    server.use(http.get("/api/health", () => HttpResponse.json(createSystemStatus({ unread_files: unread }))));
    const queryClient = createTestQueryClient();
    const view = renderWithAppState(<AppsPage />, { ...STATE_WITH_RESTART_EPOCH, queryClient });
    const strip = await view.findByTestId("unread-edits");
    expect(within(strip).getByRole("button", { name: "Reload changed" })).toBeDefined();
    expect(view.getAllByRole("button", { name: "Reload changed" })).toHaveLength(1);

    unread = [];
    await act(() => queryClient.invalidateQueries({ queryKey: queryKeys.systemStatus() }));
    await waitFor(() => expect(view.queryByTestId("unread-edits")).toBeNull());
    expect(view.getByTestId("btn-reload-changed")).toBeDefined();
  });

  describe("with one failing, one running and one stopped app", () => {
    beforeEach(() => {
      serveApps(
        createGridEntryFor("walkway", "stopped"),
        createAppGridEntry({
          app: { app_key: "porch", display_name: "porch" },
          activity: {
            last_error: {
              error: {
                error_message: "light.stair_lamp",
                error_type: "EntityNotFoundError",
                ts: 1000,
                failure_count: 1,
              },
              failed_instances: ["inst_0"],
              other_instances: [],
            },
          },
        }),
        createAppGridEntry({ app: { app_key: "attic", display_name: "attic" } }),
      );
    });

    const rowOrder = (container: HTMLElement) =>
      [...container.querySelectorAll("[data-testid^='app-row-']")].map((row) =>
        row.getAttribute("data-testid")?.replace("app-row-", ""),
      );

    it("names the failing app in the headline and lists every app by name", async () => {
      const { findByTestId, getByRole, getByTestId, container } = renderPage();
      expect((await findByTestId("app-row-porch")).textContent).toContain("raised EntityNotFoundError");
      expect(getByRole("heading", { level: 1 }).textContent).toBe("1 app has problems.");
      expect(getByTestId("apps-problems").textContent).toBe("porch 1 run failed");
      expect(getByTestId("headline").textContent).toMatch(/1 more running, 1 stopped\. Last restart /);
      expect(rowOrder(container)).toEqual(["attic", "porch", "walkway"]);
    });

    it("sorts by status from the URL, problems first and stopped last", async () => {
      mockSearch = "sort=status";
      const { findByTestId, container } = renderPage();
      await findByTestId("app-row-porch");
      expect(rowOrder(container)).toEqual(["porch", "attic", "walkway"]);
    });

    it("filters by status from the URL", async () => {
      mockSearch = "status=stopped";
      const { findByTestId, container } = renderPage();
      await findByTestId("app-row-walkway");
      expect(rowOrder(container)).toEqual(["walkway"]);
    });

    it("picking a status writes it to the URL, with a count beside each", async () => {
      const user = userEvent.setup();
      const { findByTestId, findByRole } = renderPage();
      await user.click(await findByTestId("apps-status"));
      await user.click(await findByRole("menuitemradio", { name: "Problems1" }));
      expect(mockNavigate).toHaveBeenCalledWith("/apps?status=problems", { replace: true });
    });
  });

  it("writes the picked sort to the URL", async () => {
    const user = userEvent.setup();
    serveApps(actingEntry);
    const { findByTestId, findAllByRole } = renderPage();
    await user.click(await findByTestId("apps-sort"));
    await user.click((await findAllByRole("menuitemradio"))[1]);
    expect(mockNavigate).toHaveBeenCalledWith("/apps?sort=status", { replace: true });
  });

  it("drops a filter from the URL when it's set back to its default", async () => {
    mockSearch = "status=running&sort=status&search=stair";
    const user = userEvent.setup();
    serveApps(actingEntry);
    const { findByTestId, findAllByRole, getByTestId } = renderPage();
    await user.click(await findByTestId("apps-status"));
    await user.click((await findAllByRole("menuitemradio"))[0]);
    expect(mockNavigate).toHaveBeenLastCalledWith("/apps?search=stair&sort=status", { replace: true });

    await user.click(getByTestId("apps-sort"));
    await user.click((await findAllByRole("menuitemradio"))[0]);
    expect(mockNavigate).toHaveBeenLastCalledWith("/apps?search=stair", { replace: true });

    await user.clear(getByTestId("apps-search"));
    expect(mockNavigate).toHaveBeenLastCalledWith("/apps", { replace: true });
  });

  it("links to the rest when more apps have problems than the headline names", async () => {
    serveApps(...Array.from({ length: NAMED_PROBLEMS + 2 }, (_, i) => createGridEntryFor(`app_${i}`, "failed")));
    const user = userEvent.setup();
    const { findByRole, getByTestId } = renderPage();
    await user.click(await findByRole("button", { name: "Show 2 more" }));
    expect(within(getByTestId("apps-problems")).getAllByRole("link")).toHaveLength(NAMED_PROBLEMS);
    expect(mockNavigate).toHaveBeenCalledWith("/apps?status=problems", { replace: true });
  });

  describe("with an app that has several instances", () => {
    beforeEach(() => {
      const instance = (instance_name: string, status: "running" | "stopped") =>
        createInstance({ app_key: "lights", instance_name, status });
      serveApps(
        createAppGridEntry({
          app: {
            app_key: "lights",
            display_name: "Lights",
            instance_count: 2,
            instances: [instance("kitchen", "stopped"), instance("hall", "running")],
          },
        }),
      );
    });

    it("gives each one a line under the app", async () => {
      const { findByTestId, getByTestId } = renderPage();
      expect((await findByTestId("app-row-lights")).textContent).toBe("Lights1 of 2 running");
      expect(getByTestId("app-row-lights-kitchen").textContent).toBe("kitchenStopped");
      const hall = getByTestId("app-row-lights-hall");
      expect(hall.textContent).toBe("hallRunningNo runs");
      expect(within(hall).getByRole("link", { name: "Lights, hall" }).getAttribute("href")).toBe(
        "/apps/lights?instance=hall",
      );
    });

    it("lists only the instances with the picked status", async () => {
      mockSearch = "status=stopped";
      const { findByTestId, queryByTestId } = renderPage();
      expect(await findByTestId("app-row-lights-kitchen")).toBeDefined();
      expect(queryByTestId("app-row-lights-hall")).toBeNull();
    });
  });

  describe("after a long outage", () => {
    const serveRestart = (down_seconds: number) =>
      server.use(
        http.get("/api/diagnostics/history", () =>
          HttpResponse.json(
            createDiagnosticsHistory({
              restarts: [
                { type: "session_start", ts: Date.now() / 1000, session_id: 2, previous_end: "clean", down_seconds },
              ],
            }),
          ),
        ),
      );

    it("says how long no app could run", async () => {
      serveRestart(OUTAGE_MIN_SECONDS);
      serveApps(createGridEntryFor("a"));
      const { findByTestId } = renderPage();
      expect((await findByTestId("outage")).textContent).toMatch(/^Hassette was down from .+ to .+M\. Handlers/);
    });

    it("says how long Home Assistant was lost, once it's back", async () => {
      const back = createConnectionOutage(Date.now() / 1000, OUTAGE_MIN_SECONDS);
      let lost: typeof back = { ...back, ending: "still_down", ended_ts: null };
      server.use(
        http.get("/api/diagnostics/history", () => HttpResponse.json(createDiagnosticsHistory({ outages: [lost] }))),
      );
      serveApps(createGridEntryFor("a"));
      const queryClient = createTestQueryClient();
      const { findByTestId, queryByTestId } = renderWithAppState(<AppsPage />, {
        ...STATE_WITH_RESTART_EPOCH,
        queryClient,
      });
      await findByTestId("app-row-a");
      await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(queryByTestId("outage")).toBeNull();

      lost = back;
      await act(() => queryClient.invalidateQueries({ queryKey: queryKeys.outages() }));
      expect((await findByTestId("outage")).textContent).toMatch(
        /^Hassette lost Home Assistant from .+ to .+M\. Handlers didn’t see what changed in Home Assistant\./,
      );
    });

    it("asks again until the history knows Home Assistant is back", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      onTestFinished(() => void vi.useRealTimers());
      const back = createConnectionOutage(Date.now() / 1000, OUTAGE_MIN_SECONDS);
      let asked = 0;
      server.use(
        http.get("/api/diagnostics/history", () => {
          asked += 1;
          const outage: typeof back = asked === 1 ? { ...back, ending: "still_down", ended_ts: null } : back;
          return HttpResponse.json(createDiagnosticsHistory({ outages: [outage] }));
        }),
      );
      serveApps(createGridEntryFor("a"));
      const { findByTestId, queryByTestId } = renderPage();
      await findByTestId("app-row-a");
      await vi.waitFor(() => expect(asked).toBe(1));
      expect(queryByTestId("outage")).toBeNull();

      await vi.advanceTimersByTimeAsync(STILL_LOST_REFETCH_MS);
      expect((await findByTestId("outage")).textContent).toContain("lost Home Assistant");

      await vi.advanceTimersByTimeAsync(3 * STILL_LOST_REFETCH_MS);
      expect(asked).toBe(2);
    });

    it("stays hidden once closed, until a later one", async () => {
      onTestFinished(() => localStorage.clear());
      const now = Date.now() / 1000;
      let outages = [createConnectionOutage(now - 3600, OUTAGE_MIN_SECONDS)];
      server.use(http.get("/api/diagnostics/history", () => HttpResponse.json(createDiagnosticsHistory({ outages }))));
      serveApps(createGridEntryFor("a"));
      const first = renderPage();
      await userEvent.click(within(await first.findByTestId("outage")).getByRole("button", { name: "Hide" }));
      expect(first.queryByTestId("outage")).toBeNull();
      first.unmount();

      // An earlier outage doesn't show up in its place.
      outages = [...outages, createConnectionOutage(now - 7200, OUTAGE_MIN_SECONDS)];
      const queryClient = createTestQueryClient();
      const again = renderWithAppState(<AppsPage />, { ...STATE_WITH_RESTART_EPOCH, queryClient });
      await again.findByTestId("app-row-a");
      await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(again.queryByTestId("outage")).toBeNull();

      outages = [createConnectionOutage(now, OUTAGE_MIN_SECONDS), ...outages];
      await act(() => queryClient.invalidateQueries({ queryKey: queryKeys.outages() }));
      expect(await again.findByTestId("outage")).toBeDefined();
    });

    it("leaves out an ordinary restart", async () => {
      serveRestart(OUTAGE_MIN_SECONDS - 1);
      serveApps(createGridEntryFor("a"));
      const queryClient = createTestQueryClient();
      const { findByTestId, queryByTestId } = renderWithAppState(<AppsPage />, {
        ...STATE_WITH_RESTART_EPOCH,
        queryClient,
      });
      await findByTestId("app-row-a");
      await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(
        queryClient
          .getQueryCache()
          .getAll()
          .every((query) => query.state.status !== "error"),
      ).toBe(true);
      expect(queryByTestId("outage")).toBeNull();
    });
  });

  it("follows live status over the fetched one", async () => {
    serveApps(createGridEntryFor("a", "running"));
    const { findByTestId, getByRole } = renderPage();
    await findByTestId("app-row-a");

    act(() => {
      useAppStore.getState().updateAppStatus(
        "a",
        {
          status: "failed",
          instance_name: "inst_0",
          status_revision: 101,
          exception: "boom",
          exception_type: "ValueError",
        },
        { app_status: "failed", status_revision: 101 },
      );
    });

    expect(getByRole("heading", { level: 1 }).textContent).toBe("1 app has problems.");
    expect((await findByTestId("app-row-a")).textContent).toContain("ValueError while starting");
  });

  it.each([
    { case: "was lost", losses: [{ name: "Runs not saved", count: 61 }], title: "No problems found." },
    { case: "couldn't be checked", losses: null, title: "Couldn't check every app." },
  ])("doesn't say all is well when history $case", async ({ losses, title }) => {
    const queries: URLSearchParams[] = [];
    server.use(
      http.get("/api/timeline", ({ request }) => {
        queries.push(new URL(request.url).searchParams);
        return HttpResponse.json({ entries: [], next_cursor: null, losses, heartbeat_interval_seconds: 30 });
      }),
    );
    serveApps(createGridEntryFor("quiet_app"));
    const { findByRole, getByTestId } = renderPage();
    const link = await findByRole("link", { name: "See Diagnostics" });
    expect(link.getAttribute("href")).toBe("/diagnostics");
    expect(getByTestId("headline").dataset.tone).toBe("warn");
    expect(within(getByTestId("headline")).getByRole("heading").textContent).toBe(title);
    expect(getByTestId("app-row-quiet_app").textContent).toContain("No runs found");
    expect(queries[0].has("since")).toBe(true);
  });

  it("keeps saying it couldn't check while it checks again for a newly picked range", async () => {
    serveApps(createGridEntryFor("quiet_app"));
    const queryClient = createTestQueryClient();
    const { findByText, getByTestId } = renderWithAppState(<AppsPage />, { ...STATE_WITH_RESTART_EPOCH, queryClient });
    await findByText("No apps have problems.");

    server.use(http.get("/api/timeline", () => HttpResponse.json({ detail: "db down" }, { status: 503 })));
    act(() => useAppStore.setState({ timePreset: "7d" }));
    await findByText("Couldn't check every app.");

    let checking = false;
    server.use(
      http.get("/api/timeline", () => {
        checking = true;
        return new Promise<never>(() => {});
      }),
    );
    act(() => void queryClient.refetchQueries({ queryKey: queryKeys.timelineLosses(), type: "active" }));
    await waitFor(() => expect(checking).toBe(true));
    expect(getByTestId("headline").textContent).toContain("Couldn't check every app.");
  });

  it("says why an app left out by only_apps isn't running", async () => {
    serveApps(createAppGridEntry({ app: { app_key: "left", status: "blocked", block_reason: "only_app" } }));
    const { findByTestId, getByTestId } = renderPage();
    expect((await findByTestId("app-row-left")).textContent).toContain("Left out by only_apps or --app");
    expect(getByTestId("headline").dataset.tone).toBe("good");
  });

  it("names the error of an app that failed without a message", async () => {
    const entry = createGridEntryFor("a", "failed");
    entry.app.instances = [createInstance({ status: "failed", error_type: "TimeoutError", error_message: "" })];
    serveApps(entry);
    const { findByTestId } = renderPage();
    expect((await findByTestId("app-row-a")).textContent).toContain("TimeoutError while starting");
  });

  it("finds an app by the name of its only instance", async () => {
    mockSearch = "search=kitchen";
    const app = { app_key: "lights", instances: [createInstance({ instance_name: "kitchen" })] };
    serveApps(createAppGridEntry({ app }), createGridEntryFor("alarm_app"));
    const { findByTestId, queryByTestId } = renderPage();
    expect(await findByTestId("app-row-lights")).toBeDefined();
    expect(queryByTestId("app-row-alarm_app")).toBeNull();
  });

  it("searches what an app did, and says when nothing matches", async () => {
    mockSearch = "search=turn_off";
    serveApps(actingEntry, createGridEntryFor("alarm_app"));
    const { findByTestId, queryByTestId } = renderPage();
    expect(await findByTestId("app-row-stair_lights")).toBeDefined();
    expect(queryByTestId("app-row-alarm_app")).toBeNull();
  });

  it("lists the calls to an entity the search names, and shows the rest on request", async () => {
    mockSearch = "search=ceiling";
    const limits: string[] = [];
    server.use(
      http.get("/api/calls", ({ request }) => {
        limits.push(new URL(request.url).searchParams.get("limit") ?? "");
        return HttpResponse.json({
          targets: [
            {
              kind: "entity",
              id: "light.stair_ceiling",
              name: "Stair ceiling",
              call_count: 7,
              last_called_ts: 1000,
            },
          ],
          calls: [
            {
              call: createApiWrite({ app_key: "stair_lights", outcome: "rejected" }),
              execution: createExecution("handler", { execution_id: "run-9" }),
              handler: { kind: "handler", id: 3, name: "darken", handler_method: "darken", instance_name: "inst_0" },
            },
          ],
          total: 7,
        });
      }),
    );
    const user = userEvent.setup();
    serveApps(actingEntry);
    const { findByTestId, findByRole } = renderPage();

    const section = await findByTestId("target-calls");
    expect(section.textContent).toContain("Calls to Stair ceiling, since the last restart");
    expect(section.textContent).toContain("Stair lights");
    expect(section.textContent).toContain("Refused");
    expect(section.querySelector("a")?.getAttribute("href")).toBe(
      "/apps/stair_lights/handlers/listener/3/exec/run-9?instance=inst_0",
    );

    await user.click(await findByRole("button", { name: "Show all 7 calls" }));
    await vi.waitFor(() => expect(limits).toEqual(["5", "500"]));
  });

  it("heads the calls with the search when it matches several entities", async () => {
    mockSearch = "search=stair";
    const target = (id: string) => ({ kind: "entity", id, name: null, call_count: 1, last_called_ts: 1000 });
    server.use(
      http.get("/api/calls", () =>
        HttpResponse.json({
          targets: [target("light.stair_ceiling"), target("light.stair_lamp")],
          calls: [{ call: createApiWrite({ app_key: "stair_lights" }), execution: null, handler: null }],
          total: 1,
        }),
      ),
    );
    serveApps(actingEntry);
    const { findByTestId } = renderPage();
    expect((await findByTestId("target-calls")).textContent).toContain(
      "Calls to entities matching “stair”, since the last restart",
    );
  });

  it("keeps the apps a search found when the calls can't be read", async () => {
    mockSearch = "search=stair";
    server.use(http.get("/api/calls", () => HttpResponse.json({ detail: "db down" }, { status: 503 })));
    serveApps(actingEntry);
    const { findByText, getByTestId } = renderPage();
    expect(await findByText("Calls to entities couldn't be read.")).toBeDefined();
    expect(getByTestId("app-row-stair_lights")).toBeDefined();
  });

  it("says when a search matches no app, and which range its calls were searched in", async () => {
    mockSearch = "search=nothing-here";
    serveApps(actingEntry);
    const { findByTestId } = renderPage();
    expect((await findByTestId("nothing-matches")).textContent).toContain("nothing-here");
    expect((await findByTestId("no-target-calls")).textContent).toBe(
      "No calls to a matching entity since the last restart",
    );
  });

  it("leaves out having no calls when the search matched an app", async () => {
    mockSearch = "search=stair";
    let asked = false;
    server.use(
      http.get("/api/calls", () => {
        asked = true;
        return HttpResponse.json({ targets: [], calls: [], total: 0 });
      }),
    );
    serveApps(actingEntry);
    const { findByTestId, queryByTestId } = renderPage();
    await findByTestId("app-row-stair_lights");
    await vi.waitFor(() => expect(asked).toBe(true));
    await act(async () => {});
    expect(queryByTestId("no-target-calls")).toBeNull();
  });

  describe("with an entity picked in Jump to", () => {
    const kitchen = { kind: "entity", id: "light.kitchen", name: "Kitchen", call_count: 3, last_called_ts: 1000 };

    beforeEach(() => {
      mockSearch = "status=stopped&target=entity%3Alight.kitchen";
      serveApps(actingEntry);
    });

    it("lists only the calls to it", async () => {
      const asked: string[] = [];
      server.use(
        http.get("/api/calls", ({ request }) => {
          const params = new URL(request.url).searchParams;
          asked.push(`${params.get("target_kind")} ${params.get("target_id")} ${params.get("search")}`);
          return HttpResponse.json({
            targets: [kitchen],
            calls: [{ call: createApiWrite({ app_key: "stair_lights" }), execution: null, handler: null }],
            total: 1,
          });
        }),
      );
      const { findByTestId, queryByTestId } = renderPage();
      expect((await findByTestId("target-calls")).textContent).toContain("Calls to Kitchen, since the last restart");
      expect(asked).toEqual(["entity light.kitchen null"]);
      expect(queryByTestId("apps-list")).toBeNull();
      expect(queryByTestId("nothing-matches")).toBeNull();
    });

    it("says when it had no calls in the range", async () => {
      server.use(
        http.get("/api/entities/names", () => HttpResponse.json({ names: { "light.kitchen": "Kitchen" } })),
        http.get("/api/calls", () => HttpResponse.json({ targets: [], calls: [], total: 0 })),
      );
      const { findByText } = renderPage();
      expect(await findByText("No calls to Kitchen since the last restart")).toBeDefined();
    });

    it("gives an area's id, since only entities' names are known", async () => {
      mockSearch = "target=area%3Akitchen";
      server.use(http.get("/api/calls", () => HttpResponse.json({ targets: [], calls: [], total: 0 })));
      const { findByText } = renderPage();
      expect(await findByText("No calls to kitchen since the last restart")).toBeDefined();
    });

    it("shows the latest calls first, and all of them on request", async () => {
      const limits: string[] = [];
      server.use(
        http.get("/api/calls", ({ request }) => {
          limits.push(new URL(request.url).searchParams.get("limit") ?? "");
          return HttpResponse.json({
            targets: [kitchen],
            calls: [{ call: createApiWrite({ app_key: "stair_lights" }), execution: null, handler: null }],
            total: 60,
          });
        }),
      );
      const user = userEvent.setup();
      const { findByRole } = renderPage();
      await user.click(await findByRole("button", { name: "Show all 60 calls" }));
      await vi.waitFor(() => expect(limits).toEqual(["50", "500"]));
    });

    it("names it when its calls can't be read", async () => {
      server.use(
        http.get("/api/entities/names", () => HttpResponse.json({ names: { "light.kitchen": "Kitchen" } })),
        http.get("/api/calls", () => HttpResponse.json({ detail: "db down" }, { status: 503 })),
      );
      const { findByText } = renderPage();
      expect(await findByText("Calls to Kitchen couldn't be read.")).toBeDefined();
    });

    it("goes back to the apps when cleared, or when something is searched", async () => {
      const user = userEvent.setup();
      const { findByRole, getByTestId } = renderPage();
      await user.click(await findByRole("button", { name: "Clear entity light.kitchen" }));
      expect(mockNavigate).toHaveBeenLastCalledWith("/apps?status=stopped", { replace: true });

      await user.type(getByTestId("apps-search"), "p");
      expect(mockNavigate).toHaveBeenLastCalledWith("/apps?search=p&status=stopped", { replace: true });
    });
  });

  it("shows the apps when the address names no kind of target Hassette records", async () => {
    mockSearch = "target=planet%3Amars";
    serveApps(actingEntry);
    const { findByTestId } = renderPage();
    expect(await findByTestId("app-row-stair_lights")).toBeDefined();
  });

  it("keeps its filters for an app page's link back", async () => {
    mockSearch = "status=running&window=24h";
    serveApps(actingEntry);
    const { findByTestId } = renderPage();
    await findByTestId("app-row-stair_lights");
    expect(useAppStore.getState().appsQuery).toBe("status=running&window=24h");
  });

  it("says so when there are no apps", async () => {
    const { findByRole } = renderPage();
    expect((await findByRole("heading", { level: 1 })).textContent).toBe("No apps are set up.");
  });

  describe("polling while an enrichment failure is on screen", () => {
    beforeEach(() => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
    });
    afterEach(() => {
      vi.useRealTimers();
    });

    function serveGrid(responses: Array<Parameters<typeof createAppGridEntry>[0]>): { calls: () => number } {
      let calls = 0;
      server.use(
        http.get(APP_GRID_URL, () => {
          const entry = responses[Math.min(calls, responses.length - 1)];
          calls++;
          return HttpResponse.json({ apps: [createAppGridEntry(entry)], since: 1000 });
        }),
      );
      return { calls: () => calls };
    }

    it("refetches while a requested part is null and stops once the grid is whole", async () => {
      const grid = serveGrid([
        { app: { app_key: "my_app" }, activity: { stats: null } },
        { app: { app_key: "my_app" } },
      ]);
      const { findByTestId } = renderPage();
      await findByTestId("app-row-my_app");
      expect(grid.calls()).toBe(1);

      await vi.advanceTimersByTimeAsync(FAILED_PART_RETRY_MS);
      await vi.waitFor(() => expect(grid.calls()).toBe(2));

      await vi.advanceTimersByTimeAsync(3 * FAILED_PART_RETRY_MS);
      expect(grid.calls()).toBe(2);
    });

    it("doesn't poll a healthy grid", async () => {
      const grid = serveGrid([{ app: { app_key: "my_app" } }]);
      const { findByTestId } = renderPage();
      await findByTestId("app-row-my_app");

      await vi.advanceTimersByTimeAsync(3 * FAILED_PART_RETRY_MS);
      expect(grid.calls()).toBe(1);
    });
  });

  it("shows a telemetry-unavailable banner when the grid endpoint returns 503", async () => {
    server.use(http.get(APP_GRID_URL, () => HttpResponse.json({ detail: "db down" }, { status: 503 })));
    const { findByTestId } = renderPage();
    expect((await findByTestId("apps-load-error")).textContent).toMatch(/telemetry unavailable/i);
  });

  it("keeps the apps it has when a refresh fails, and says so", async () => {
    serveApps(actingEntry);
    const queryClient = createTestQueryClient();
    const { findByTestId, getByTestId } = renderWithAppState(<AppsPage />, {
      ...STATE_WITH_RESTART_EPOCH,
      queryClient,
    });
    await findByTestId("apps-list");

    server.use(http.get(APP_GRID_URL, () => HttpResponse.json({ detail: "db down" }, { status: 503 })));
    await act(() => queryClient.invalidateQueries());

    expect((await findByTestId("apps-refresh-error")).textContent).toMatch(/refresh the apps. Telemetry unavailable/);
    expect(getByTestId("apps-list").textContent).toContain("Stair lights");
  });
});
