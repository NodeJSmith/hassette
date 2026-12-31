import { act, fireEvent, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import {
  createConnectionOutage,
  createDiagnosticsHistory,
  createServiceInfo,
  createSystemStatus,
} from "../test/factories";
import { createTestQueryClient } from "../test/query-test-utils";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { OUTAGE_MIN_SECONDS, OUTAGE_SHOWN_SECONDS } from "../utils/outage";
import { DiagnosticsPage } from "./diagnostics";

const SERVICES = [
  createServiceInfo({ name: "DatabaseService", part: "History" }),
  createServiceInfo({ name: "FileWatcherService", part: "App loading" }),
];

const withStatus = () =>
  server.use(http.get("/api/health", () => HttpResponse.json(createSystemStatus({ services: SERVICES }))));

const unavailable = () =>
  HttpResponse.json({ code: "telemetry_unavailable", detail: "Telemetry store unavailable" }, { status: 503 });

const withCounts = (count = 0) =>
  server.use(
    http.get("/api/diagnostics/counters", () =>
      HttpResponse.json({
        counters: [
          {
            counter: "lines",
            part: "Logs",
            name: "Log lines not saved",
            meaning: "Logs doesn't show these lines.",
            reason: "Too many lines were waiting in memory",
            kind: "loss",
            count,
          },
        ],
        slices: [],
      }),
    ),
  );

const render = () => renderWithAppState(<DiagnosticsPage />, { storeOverrides: { connection: "connected" } });

describe("DiagnosticsPage", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/diagnostics");
    withStatus();
  });

  it("says Hassette is working, and lists what happened", async () => {
    server.use(
      http.get("/api/diagnostics/history", () =>
        HttpResponse.json(
          createDiagnosticsHistory({
            outages: [
              { started_ts: 100, ended_ts: 106, duration_seconds: 6, ending: "reconnected", rows_missing: false },
            ],
          }),
        ),
      ),
    );

    const { findByText, getByRole, getByTestId } = render();

    expect(await findByText("Lost the connection for 6 seconds")).toBeDefined();
    expect(getByRole("heading", { level: 1 }).textContent).toBe("Hassette is working normally.");
    expect(getByTestId("diag-part-History").textContent).toContain("Working");
  });

  const serveOutage = () =>
    server.use(
      http.get("/api/diagnostics/history", () =>
        HttpResponse.json(
          createDiagnosticsHistory({
            restarts: [
              { type: "session_start", ts: Date.now() / 1000, session_id: 2, down_seconds: OUTAGE_MIN_SECONDS },
            ],
          }),
        ),
      ),
    );

  it("says the counts couldn't load rather than that Hassette is working after an outage", async () => {
    serveOutage();
    server.use(http.get("/api/diagnostics/counters", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
    const { findByText, findByRole } = render();

    expect(await findByText(/^Restarted, and was down for/)).toBeDefined();
    expect(await findByRole("heading", { level: 1, name: "Can’t check Hassette’s history." })).toBeDefined();
  });

  it("says in the headline that Hassette was down for a while", async () => {
    serveOutage();
    const { findByText, getByRole } = render();

    expect(await findByText(/^Restarted, and was down for/)).toBeDefined();
    expect(getByRole("heading", { level: 1 }).textContent).toMatch(/^Hassette is working, but was down from .+M\.$/);
  });

  it("says in the headline that Home Assistant was lost for a while", async () => {
    const outage = createConnectionOutage(Date.now() / 1000, OUTAGE_MIN_SECONDS);
    server.use(
      http.get("/api/diagnostics/history", () => HttpResponse.json(createDiagnosticsHistory({ outages: [outage] }))),
    );
    const { findByText, getByRole, getByTestId } = render();

    expect(await findByText(/^Lost the connection for/)).toBeDefined();
    expect(getByRole("heading", { level: 1 }).textContent).toMatch(
      /^Hassette is working, but lost Home Assistant from .+M\.$/,
    );
    expect(getByTestId("headline").textContent).toContain(
      "Handlers didn’t see what changed in Home Assistant during that time.",
    );
  });

  it("goes back to normal a day after an outage, which Activity still lists", async () => {
    const outage = createConnectionOutage(Date.now() / 1000 - OUTAGE_SHOWN_SECONDS, OUTAGE_MIN_SECONDS);
    server.use(
      http.get("/api/diagnostics/history", () => HttpResponse.json(createDiagnosticsHistory({ outages: [outage] }))),
    );
    const { findByText, getByRole } = render();

    expect(await findByText(/^Lost the connection for/)).toBeDefined();
    expect(getByRole("heading", { level: 1 }).textContent).toBe("Hassette is working normally.");
  });

  it.each([
    [0, "Details"],
    [3, "Details, something was lost or failed"],
  ])("marks the Details tab when a count is above zero: %i", async (count, name) => {
    withCounts(count);
    const { findByRole } = render();
    expect(await findByRole("tab", { name })).toBeDefined();
  });

  it("still says what's wrong when the database is the part that failed", async () => {
    server.use(http.get("/api/diagnostics/history", unavailable), http.get("/api/diagnostics/counters", unavailable));

    const { findByText, getByRole, getByTestId } = render();

    expect(await findByText("Activity can’t be read from the database.")).toBeDefined();
    expect(getByRole("heading", { level: 1 }).textContent).toBe("Hassette can’t read its history.");
    expect(getByTestId("diag-problems").textContent).toContain("History");
  });

  it("keeps saying so while it asks the database again", async () => {
    let asked = 0;
    server.use(
      http.get("/api/diagnostics/history", () => (++asked === 1 ? unavailable() : new Promise<never>(() => {}))),
      http.get("/api/diagnostics/counters", unavailable),
    );
    const queryClient = createTestQueryClient();
    const { findByText, getByRole } = renderWithAppState(<DiagnosticsPage />, {
      storeOverrides: { connection: "connected" },
      queryClient,
    });
    await findByText("Activity can’t be read from the database.");

    act(() => void queryClient.refetchQueries());

    await waitFor(() => expect(asked).toBe(2));
    expect(getByRole("heading", { level: 1 }).textContent).toBe("Hassette can’t read its history.");
  });

  it("doesn't call it working when the request never got an answer", async () => {
    server.use(http.get("/api/diagnostics/history", () => HttpResponse.error()));

    const { findByText, getByRole } = render();

    expect(await findByText(/Activity couldn’t load/)).toBeDefined();
    expect(getByRole("heading", { level: 1 }).textContent).toBe("Can’t check Hassette’s history.");
  });

  it("says so on Details when the freezes couldn't load", async () => {
    withCounts();
    server.use(http.get("/api/diagnostics/history", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
    window.history.replaceState(null, "", "/diagnostics?tab=details");

    const { findByText } = render();

    expect(await findByText("Freezes couldn’t load: boom")).toBeDefined();
  });

  it("keeps the freezes when only the counts couldn't load", async () => {
    server.use(http.get("/api/diagnostics/counters", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
    window.history.replaceState(null, "", "/diagnostics?tab=details");

    const { findByText, findByTestId } = render();

    expect(await findByText("The counts couldn’t load: boom")).toBeDefined();
    expect(await findByTestId("diag-freezes")).toBeDefined();
  });

  it("keeps a link's time range when changing tabs", async () => {
    window.history.replaceState(null, "", "/diagnostics?window=7d");

    const { findByRole } = render();

    expect((await findByRole("tab", { name: "Details" })).getAttribute("href")).toBe(
      "/diagnostics?tab=details&window=7d",
    );
  });

  it("stops calling it working when the status can't be refreshed", async () => {
    const queryClient = createTestQueryClient();
    const { findByText, getByRole } = renderWithAppState(<DiagnosticsPage />, {
      storeOverrides: { connection: "connected" },
      queryClient,
    });
    await findByText("Hassette is working normally.");
    server.use(http.get("/api/health", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));

    await act(() => queryClient.refetchQueries());

    await waitFor(() => expect(getByRole("heading", { level: 1 }).textContent).toBe("Can’t read Hassette’s status."));
  });

  it("keeps a failure other than the database's on screen while it asks again", async () => {
    let asked = 0;
    const failing = () => HttpResponse.json({ detail: "boom" }, { status: 500 });
    server.use(http.get("/api/diagnostics/history", () => (++asked === 1 ? failing() : new Promise<never>(() => {}))));
    const queryClient = createTestQueryClient();
    const { findByText, getByRole } = renderWithAppState(<DiagnosticsPage />, {
      storeOverrides: { connection: "connected" },
      queryClient,
    });
    await findByText("Activity couldn’t load: boom");

    act(() => void queryClient.refetchQueries());

    await waitFor(() => expect(asked).toBe(2));
    expect(getByRole("heading", { level: 1 }).textContent).toBe("Can’t check Hassette’s history.");
  });

  it("doesn't call it working when the history couldn't load", async () => {
    server.use(http.get("/api/diagnostics/history", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));

    const { findByText, getByRole } = render();

    expect(await findByText("Activity couldn’t load: boom")).toBeDefined();
    expect(getByRole("heading", { level: 1 }).textContent).toBe("Can’t check Hassette’s history.");
  });

  it("opens the part with a problem, showing its error", async () => {
    server.use(
      http.get("/api/health", () =>
        HttpResponse.json(
          createSystemStatus({
            services: [
              createServiceInfo({
                name: "FileWatcherService",
                part: "App loading",
                status: "failed",
                error: "inotify watch limit reached",
              }),
            ],
          }),
        ),
      ),
    );

    const { findByText } = render();

    expect(await findByText("inotify watch limit reached")).toBeDefined();
  });

  it("opens a part to the services in it", async () => {
    const { findByTestId, queryByText } = render();
    const part = await findByTestId("diag-part-History");
    expect(queryByText("DatabaseService")).toBeNull();

    fireEvent.click(part.querySelector("[role=button]")!);

    expect(queryByText("DatabaseService")).not.toBeNull();
  });

  it("lists every counter under Details, at zero too, after saying whether anything was lost", async () => {
    withCounts();
    window.history.replaceState(null, "", "/diagnostics?tab=details");

    const { findByTestId, getByTestId } = render();

    expect((await findByTestId("diag-counter")).textContent).toMatch(/^Log lines not saved.*0$/);
    expect(getByTestId("diag-verdict").textContent).toContain("Nothing was lost or failed");
  });

  it("lights up the part a link went to, then lets it go", async () => {
    withCounts();
    window.history.replaceState(null, "", "/diagnostics?tab=details&part=Logs");

    const { findByTestId } = render();
    const section = (await findByTestId("diag-counter")).closest("section");

    expect(section?.dataset.lit).toBe("true");
    await waitFor(() => expect(section?.dataset.lit).toBeUndefined(), { timeout: 3000 });
  });
});
