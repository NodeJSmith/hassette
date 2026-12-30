import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { LogCountGroup, LogEntry } from "../api/endpoints";
import { ROLL_RANGE_MS } from "../components/logs/use-log-data";
import { createAppList, createAppSummary, createLogCountGroup, createLogEntry } from "../test/factories";
import { createWouterMock } from "../test/mock-wouter";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { LogsPage } from "./logs";

let mockSearch = "";
const mockNavigate = vi.fn((url: string) => {
  mockSearch = url.split("?")[1] ?? "";
});

vi.mock("wouter", () =>
  createWouterMock({
    useSearch: () => mockSearch,
    useLocation: () => ["/logs", mockNavigate],
  }),
);

const NOW_SECONDS = Date.now() / 1000;
const RUN_ID = "019716f4-6c00-7000-8000-000000000001";

const listRequests: URL[] = [];

/** Serves the list, its counts, and nothing new since. */
function serveLogs(entries: LogEntry[], groups: LogCountGroup[] = []) {
  server.use(
    http.get("/api/logs", ({ request }) => {
      listRequests.push(new URL(request.url));
      return HttpResponse.json({ entries, next_cursor: null, snapshot_id: 100 });
    }),
    http.get("/api/logs/counts", ({ request }) => {
      const arrivals = new URL(request.url).searchParams.has("after_id");
      return HttpResponse.json({ groups: arrivals ? [] : groups, snapshot_id: 100 });
    }),
  );
}

const renderPage = () => renderWithAppState(<LogsPage />, { storeOverrides: { restartEpochSeconds: 1 } });

const errorLine = createLogEntry({
  id: 7,
  timestamp: NOW_SECONDS,
  level: "ERROR",
  app_key: "stair_lights",
  message: "light.stair_lamp not found",
  exc_info: "Traceback: boom",
  execution_id: RUN_ID,
  execution_kind: "handler",
  listener_id: 3,
  handler: { kind: "handler", id: 3, name: "n", handler_method: "s.App.light_the_stairs", instance_name: "a" },
});

beforeEach(() => {
  mockSearch = "";
  mockNavigate.mockClear();
  listRequests.length = 0;
});

// Loaded up front, so a test never waits out its timeout on the lazy import.
beforeAll(() => import("../components/logs/log-view"));

describe("LogsPage", () => {
  it("leads with the errors and lists each line in full", async () => {
    serveLogs(
      [errorLine],
      [
        createLogCountGroup({ level: "ERROR", count: 1, latest_timestamp: NOW_SECONDS }),
        createLogCountGroup({ app_key: null, author: "framework", level: "INFO", count: 57 }),
      ],
    );
    renderPage();

    expect((await screen.findByRole("heading", { level: 1 })).textContent).toBe("1 error since the last restart.");
    const line = await screen.findByTestId("log-line");
    expect(line.textContent).toContain("Error light.stair_lamp not found");
    expect(screen.getByTestId("not-listed").textContent).toBe("Not listed: 57 info lines from Hassette itself.");
  });

  it.each([
    { file_name: "stair_lights.py", shown: ["stair_lights.py:44", "Logger hassette.apps.stairs"] },
    // Stored before file names were saved.
    { file_name: null, shown: ["hassette.apps.stairs:44"] },
  ])("says where an opened line was written (file name $file_name)", async ({ file_name, shown }) => {
    serveLogs([{ ...errorLine, file_name, lineno: 44, logger_name: "hassette.apps.stairs" }]);
    renderPage();

    await userEvent.click(await screen.findByRole("button", { expanded: false, name: /stair_lamp/ }));

    const detail = screen.getByTestId("log-line-detail");
    for (const text of shown) expect(detail.textContent).toContain(text);
    expect(detail.textContent?.includes("Logger ")).toBe(file_name !== null);
  });

  it("opens a line in place, with its traceback and links", async () => {
    serveLogs([errorLine]);
    renderPage();

    await userEvent.click(await screen.findByRole("button", { expanded: false, name: /stair_lamp/ }));

    const detail = screen.getByTestId("log-line-detail");
    expect(detail.textContent).toContain("Traceback: boom");
    expect(detail.textContent).toContain("Handler light_the_stairs");
    expect(within(detail).getByText("Open this run").getAttribute("href")).toContain(`/exec/${RUN_ID}`);
    expect(within(detail).getByText("Logs around this time").getAttribute("href")).toBe(
      `/logs?at=${NOW_SECONDS}&execution_id=${RUN_ID}`,
    );
  });

  it("shows an opened line's call stack apart from its message", async () => {
    serveLogs([{ ...errorLine, exc_info: null, stack: "Loop thread stack: boom" }]);
    renderPage();

    const row = await screen.findByRole("button", { expanded: false, name: /stair_lamp/ });
    expect(row.textContent).not.toContain("Loop thread stack");
    await userEvent.click(row);

    expect(screen.getByTestId("log-line-detail").querySelector("pre")?.textContent).toContain(
      "Loop thread stack: boom",
    );
  });

  it("lists the lines a filter in the address asks for", async () => {
    mockSearch = "level=error,warning&sort=oldest";
    serveLogs([errorLine]);
    renderPage();

    await screen.findByTestId("log-line");
    const query = listRequests[0].searchParams;
    expect(query.getAll("level")).toEqual(["ERROR", "CRITICAL", "WARNING"]);
    expect(query.get("author")).toBe("all");
    expect(query.get("sort")).toBe("oldest");
  });

  it("says when nothing was logged", async () => {
    serveLogs([]);
    renderPage();
    expect((await screen.findByTestId("nothing-matches")).textContent).toContain("Nothing was logged since");
  });

  it("says when the logs can't be read", async () => {
    server.use(http.get("/api/logs", () => new HttpResponse(null, { status: 503 })));
    renderPage();
    expect((await screen.findByTestId("logs-load-error")).textContent).toContain("database is unreachable");
  });

  it("shows the moment a run names, with its lines marked and a way back", async () => {
    mockSearch = `execution_id=${RUN_ID}&from=%2Fapps%2Fstair_lights`;
    const other = createLogEntry({ id: 8, timestamp: NOW_SECONDS - 1, message: "something else" });
    server.use(
      http.get(`/api/executions/:id`, () =>
        HttpResponse.json({ execution: null, api_writes: [], api_writes_truncated: false, logs: [errorLine] }),
      ),
    );
    serveLogs([errorLine, other]);
    renderPage();

    const headline = await screen.findByTestId("headline");
    expect(headline.textContent).toContain("Handler light_the_stairs ran in stair_lights. The run's line is marked");
    expect(within(headline).getByText("Back to the run").getAttribute("href")).toBe("/apps/stair_lights");
    await waitFor(() => expect(screen.getAllByTestId("log-line")).toHaveLength(2));
    expect(screen.getAllByTestId("log-line").map((line) => line.dataset.marked)).toEqual(["true", undefined]);

    const query = listRequests[0].searchParams;
    expect(Number(query.get("until")) - Number(query.get("since"))).toBe(600);
    await userEvent.click(screen.getByRole("button", { name: "Show 5 more minutes before" }));
    await waitFor(() => {
      const wider = listRequests[listRequests.length - 1].searchParams;
      expect(Number(wider.get("until")) - Number(wider.get("since"))).toBe(900);
    });
  });

  it("says so when the handler in the address can't be looked up", async () => {
    mockSearch = "handler=on_motion";
    server.use(http.get("/api/logs/counts", () => new HttpResponse(null, { status: 503 })));
    renderPage();
    expect((await screen.findByTestId("logs-load-error")).textContent).toContain("database is unreachable");
  });

  it("reads on until the line a moment was opened for is on screen", async () => {
    mockSearch = "at=100&line_id=1";
    const newer = createLogEntry({ id: 2, message: "a later line" });
    const asked = createLogEntry({ id: 1, message: "the line asked about" });
    serveLogs([]);
    server.use(
      http.get("/api/logs", ({ request }) => {
        const first = !new URL(request.url).searchParams.has("cursor");
        return HttpResponse.json({
          entries: [first ? newer : asked],
          next_cursor: first ? "next" : null,
          snapshot_id: 100,
        });
      }),
    );
    renderPage();
    await waitFor(() => expect(screen.getAllByTestId("log-line")).toHaveLength(2));
  });

  it("loads the next page when the end of the list comes near, and waits to be asked after a failure", async () => {
    const watched: (() => void)[] = [];
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(private readonly report: (entries: { isIntersecting: boolean }[]) => void) {}
        observe() {
          watched.push(() => this.report([{ isIntersecting: true }]));
        }
        disconnect() {}
      },
    );
    try {
      let broken = true;
      let firstPageReads = 0;
      serveLogs([]);
      const added = createLogCountGroup({ level: "INFO", count: 1, latest_timestamp: NOW_SECONDS });
      server.use(
        http.get("/api/logs/counts", ({ request }) => {
          const arrivals = new URL(request.url).searchParams.has("after_id");
          return HttpResponse.json({ groups: arrivals ? [added] : [], snapshot_id: 100 });
        }),
        http.get("/api/logs", ({ request }) => {
          const first = !new URL(request.url).searchParams.has("cursor");
          if (first) firstPageReads += 1;
          if (!first && broken) return HttpResponse.json({ code: "x", detail: "No" }, { status: 400 });
          return HttpResponse.json({
            entries: [createLogEntry({ id: first ? 2 : 1, message: first ? "newer" : "older" })],
            next_cursor: first ? "next" : null,
            snapshot_id: 100,
          });
        }),
      );
      renderPage();
      await waitFor(() => expect(watched.length).toBeGreaterThan(0));
      expect(screen.getAllByTestId("log-line")).toHaveLength(1);

      act(() => watched[watched.length - 1]());
      await screen.findByTestId("logs-more-retry");
      // Reading the list again for new lines isn't a reason to try the failed page again.
      const reads = firstPageReads;
      await vi.waitFor(() => expect(firstPageReads).toBeGreaterThan(reads), { timeout: 8000 });
      const retry = await screen.findByTestId("logs-more-retry");
      broken = false;
      await userEvent.click(retry);

      await waitFor(() => expect(screen.getAllByTestId("log-line")).toHaveLength(2));
      expect(screen.queryByTestId("logs-more")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  }, 15_000);

  it("counts an error logged since, even when the filters don't list it", async () => {
    mockSearch = "level=info";
    serveLogs([]);
    const newError = createLogCountGroup({ level: "ERROR", count: 1, latest_timestamp: NOW_SECONDS });
    server.use(
      http.get("/api/logs/counts", ({ request }) => {
        const arrivals = new URL(request.url).searchParams.has("after_id");
        return HttpResponse.json({ groups: arrivals ? [newError] : [], snapshot_id: 100 });
      }),
    );
    renderPage();
    await waitFor(() => expect(screen.getByRole("heading", { level: 1 }).textContent).toContain("1 error"));
  });

  it("offers new lines when they belong on a page that isn't loaded", async () => {
    mockSearch = "sort=oldest";
    const added = createLogCountGroup({ level: "INFO", count: 1, latest_timestamp: NOW_SECONDS });
    serveLogs([]);
    server.use(
      http.get("/api/logs", ({ request }) => {
        listRequests.push(new URL(request.url));
        return HttpResponse.json({ entries: [errorLine], next_cursor: "next", snapshot_id: 100 });
      }),
      http.get("/api/logs/counts", ({ request }) => {
        const arrivals = new URL(request.url).searchParams.has("after_id");
        return HttpResponse.json({ groups: arrivals ? [added] : [], snapshot_id: 100 });
      }),
    );
    renderPage();

    expect((await screen.findByTestId("logs-new")).textContent).toBe("Show 1 new line");
  });

  it("counts again on a quiet log, since a line's handler is known only once its run is saved", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let counted = 0;
      serveLogs([errorLine]);
      server.use(
        http.get("/api/logs/counts", ({ request }) => {
          if (!new URL(request.url).searchParams.has("after_id")) counted += 1;
          return HttpResponse.json({ groups: [], snapshot_id: 100 });
        }),
      );
      renderPage();
      await waitFor(() => expect(counted).toBeGreaterThan(0));
      const before = counted;

      await vi.advanceTimersByTimeAsync(ROLL_RANGE_MS);
      await waitFor(() => expect(counted).toBeGreaterThan(before));
    } finally {
      vi.useRealTimers();
    }
  });

  it("says which instance a line is from once an app with several is picked", async () => {
    mockSearch = "app=stair_lights";
    server.use(
      http.get("/api/apps", () =>
        HttpResponse.json(createAppList({ apps: [createAppSummary({ app_key: "stair_lights", instance_count: 2 })] })),
      ),
    );
    serveLogs([createLogEntry({ app_key: "stair_lights", instance_name: "upstairs", execution_id: null })]);
    renderPage();
    expect((await screen.findByTestId("log-instance")).textContent).toBe("upstairs");
  });
});
