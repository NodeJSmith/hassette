import { act, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useAppStore } from "../state/store";
import {
  createApiWrite,
  createAppActivityStats,
  createAppGridEntry,
  createAppGridResponse,
  createAppRun,
  createExecution,
  createGridEntryFor,
  createInstance,
  restartEpochFor,
} from "../test/factories";
import { createWouterMock } from "../test/mock-wouter";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { AppsPage, FAILED_PART_RETRY_MS } from "./apps";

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
    last_action: { run: createAppRun({ calls: [createApiWrite()], call_count: 1 }) },
    newest_run: { run: createAppRun() },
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

  it("describes what each app did, using friendly names", async () => {
    server.use(
      http.get("/api/entities/names", () => HttpResponse.json({ names: { "light.stair_ceiling": "Stair ceiling" } })),
    );
    serveApps(actingEntry);
    const { findByText, getByTestId } = renderPage();
    expect(await findByText("Stair ceiling")).toBeDefined();
    const row = getByTestId("app-row-stair_lights");
    expect(row.textContent).toContain("binary_sensor.stair_motion on → off");
    expect(row.textContent).toContain("on_motion called light.turn_off on Stair ceiling");
    expect(within(row).getByRole("link").getAttribute("href")).toBe(
      "/apps/stair_lights/handlers/listener/1/exec/run-1",
    );
  });

  it("shows the newest run when the URL picks the most recent view", async () => {
    mockSearch = "run=recent";
    serveApps(actingEntry);
    const { findByTestId } = renderPage();
    expect((await findByTestId("app-row-stair_lights")).textContent).toContain("on_motion made no calls");
  });

  it("picking a run view writes it to the URL", async () => {
    const user = userEvent.setup();
    serveApps(actingEntry);
    const { findByTestId, findByRole } = renderPage();
    await user.click(await findByTestId("apps-run"));
    await user.click(await findByRole("menuitemradio", { name: "Most recent" }));
    expect(mockNavigate).toHaveBeenCalledWith("/apps?run=recent", { replace: true });
  });

  it("lists an app with problems above the rest, with what went wrong", async () => {
    serveApps(
      createAppGridEntry({
        app: { app_key: "broken" },
        activity: {
          stats: createAppActivityStats({ total_errors: 1 }),
          last_error: {
            error: { error_message: "light.stair_lamp", error_type: "EntityNotFoundError", ts: 1000 },
            failed_instances: [],
          },
        },
      }),
      createGridEntryFor("fine"),
    );
    const { findByTestId, getByRole } = renderPage();
    const problems = await findByTestId("apps-problems");
    expect(problems.textContent).toContain("raised EntityNotFoundError: light.stair_lamp.");
    expect(problems.textContent).toContain("1 run failed");
    expect(problems.textContent).not.toContain("fine");
    expect(getByRole("heading", { level: 1 }).textContent).toBe("1 app has problems.");
  });

  it("names the stopped instance of an app whose others run", async () => {
    serveApps(
      createAppGridEntry({
        app: {
          app_key: "lights",
          instance_count: 2,
          instances: [
            createInstance({ app_key: "lights", instance_name: "kitchen", status: "stopped" }),
            createInstance({ app_key: "lights", instance_name: "hall" }),
          ],
        },
      }),
    );
    const { findByTestId, getByRole } = renderPage();

    expect((await findByTestId("app-row-lights")).textContent).toContain("kitchen stopped");
    expect(getByRole("heading", { level: 1 }).parentElement?.textContent).toContain("1 has a stopped instance.");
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
    expect((await findByTestId("app-row-a")).textContent).toContain("Failed to start: ValueError: boom.");
  });

  it("names the error of an app that failed without a message", async () => {
    const entry = createGridEntryFor("a", "failed");
    entry.app.instances = [createInstance({ status: "failed", error_type: "TimeoutError", error_message: "" })];
    serveApps(entry);
    const { findByTestId } = renderPage();
    expect((await findByTestId("app-row-a")).textContent).toContain("Failed to start: TimeoutError.");
  });

  it("searches what an app did, and says when nothing matches", async () => {
    mockSearch = "search=turn_off";
    serveApps(actingEntry, createGridEntryFor("alarm_app"));
    const { findByTestId, queryByTestId } = renderPage();
    expect(await findByTestId("app-row-stair_lights")).toBeDefined();
    expect(queryByTestId("app-row-alarm_app")).toBeNull();
  });

  it("lists the calls to a device the search names, and shows the rest on request", async () => {
    mockSearch = "search=ceiling";
    const limits: string[] = [];
    server.use(
      http.get("/api/calls", ({ request }) => {
        limits.push(new URL(request.url).searchParams.get("limit") ?? "");
        return HttpResponse.json({
          devices: [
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

    const section = await findByTestId("device-calls");
    expect(section.textContent).toContain("Calls to Stair ceiling, since the last restart");
    expect(section.textContent).toContain("Stair lights");
    expect(section.textContent).toContain("Refused");
    expect(section.querySelector("a")?.getAttribute("href")).toBe(
      "/apps/stair_lights/handlers/listener/3/exec/run-9?instance=inst_0",
    );

    await user.click(await findByRole("button", { name: "Show all 7 calls" }));
    await vi.waitFor(() => expect(limits).toEqual(["5", "500"]));
  });

  it("says when a search matches no app", async () => {
    mockSearch = "search=nothing-here";
    serveApps(actingEntry);
    const { findByTestId } = renderPage();
    expect((await findByTestId("nothing-matches")).textContent).toContain("nothing-here");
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
});
