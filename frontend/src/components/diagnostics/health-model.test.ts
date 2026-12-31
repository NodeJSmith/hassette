import { describe, expect, it } from "vitest";

import { createDiagnosticsHistory } from "@/test/factories";

import type { CounterRow } from "./counters-model";
import { calmDetail, headlineFor, type HealthInput, partsHealth, type Service } from "./health-model";
import { PART_NAMES, PARTS } from "./parts";

const service = (overrides: Partial<Service> = {}): Service => ({
  name: "DatabaseService",
  part: "History",
  status: "running",
  error: null,
  reason: null,
  ...overrides,
});

const fileWatcherFailed = service({
  name: "FileWatcherService",
  part: "App loading",
  status: "failed",
  error: "inotify watch limit reached",
});

const runsLost: CounterRow = {
  part: "History",
  name: "Runs not saved",
  meaning: "",
  kind: "loss",
  count: 12,
  reasons: [],
  bursts: [],
  firstTs: null,
  lastTs: null,
};

const input = (overrides: Partial<HealthInput> = {}): HealthInput => ({
  services: [service()],
  homeAssistantConnected: true,
  starting: false,
  appsReleased: true,
  logPersistenceActive: true,
  historyUnreadable: false,
  disconnectedSince: null,
  connectedSince: null,
  counters: [],
  range: "in the last 24 hours",
  ...overrides,
});

function headline(overrides: Partial<HealthInput> = {}, extra: { statusError?: string; down?: string } = {}) {
  const health = input(overrides);
  return headlineFor(
    {
      ...health,
      connection: "connected",
      statusError: extra.statusError ?? null,
      calm: "Calm.",
      down: extra.down ?? null,
    },
    partsHealth(health),
  );
}

const problems = (overrides: Partial<HealthInput>) =>
  partsHealth(input(overrides))
    .filter((part) => part.level !== "good")
    .map((part) => [part.part, part.level, part.status]);

describe("diagnostics headline", () => {
  it("says Hassette is working when nothing is wrong", () => {
    expect(headline()).toEqual({ tone: "good", title: "Hassette is working normally.", detail: "Calm." });
    expect(problems({})).toEqual([]);
  });

  it("says when Hassette was down, though it's working now", () => {
    expect(headline({}, { down: "down from 3:28 AM to 1:59 PM" })).toEqual({
      tone: "warn",
      title: "Hassette is working, but was down from 3:28 AM to 1:59 PM.",
      detail: "Handlers and jobs didn’t run during that time. Calm.",
    });
  });

  it("puts a part that isn't working ahead of an earlier outage", () => {
    const { title } = headline({ services: [fileWatcherFailed] }, { down: "down from 3:28 AM to 1:59 PM" });
    expect(title).toBe("App loading isn’t fully working.");
  });

  it("names the database when it can't be read, though every service says it's running", () => {
    const said = headline({ historyUnreadable: true });

    expect([said.tone, said.title]).toEqual(["bad", "Hassette can’t read its history."]);
    expect(said.detail).toContain("The database can’t be read");
    expect(problems({ historyUnreadable: true })).toEqual([["History", "bad", "Can’t be read"]]);
  });

  it("names the part with a failed service and what that means", () => {
    const said = headline({ services: [fileWatcherFailed] });

    expect(said).toEqual({
      tone: "bad",
      title: "App loading isn’t fully working.",
      detail: "Editing an app won’t reload it until Hassette restarts.",
    });
    expect(problems({ services: [fileWatcherFailed] })).toEqual([["App loading", "bad", "Failed"]]);
  });

  it("names the other broken parts after the worst one", () => {
    const said = headline({ services: [fileWatcherFailed], historyUnreadable: true, homeAssistantConnected: false });

    expect(said.title).toBe("Can’t reach Home Assistant.");
    expect(said.detail).toContain("App loading and History aren’t working either.");
  });

  it("is amber for lost records, and red only for what isn't working now", () => {
    const said = headline({ counters: [runsLost] });

    expect(said).toEqual({
      tone: "warn",
      title: "Some history is missing.",
      detail: "12 runs not saved. Calm.",
    });
    expect(problems({ counters: [runsLost] })).toEqual([["History", "warn", "Records lost"]]);
  });

  it("doesn't call it working while apps are held back or a service is busy", () => {
    expect(headline({ appsReleased: false }).title).toBe("Apps haven’t started yet.");
    expect(headline({ services: [service({ status: "starting" })] }).title).toBe("History isn’t ready.");
  });

  it("says so when log lines aren't being saved", () => {
    expect(headline({ logPersistenceActive: false }).title).toBe("Log lines aren’t being saved.");
  });

  it("waits for a first connection to Home Assistant without calling it lost", () => {
    expect(headline({ starting: true, homeAssistantConnected: false }).title).toBe("Waiting for Home Assistant.");
  });

  it("shows why it can't connect, when the service says more than that", () => {
    const why = (reason: string) =>
      partsHealth(
        input({
          services: [service({ name: "WebsocketService", part: "Home Assistant", reason })],
          homeAssistantConnected: false,
        }),
      )[0].error;

    expect(why("Home Assistant rejected the access token")).toBe("Home Assistant rejected the access token");
    expect(why("Not connected to Home Assistant")).toBeNull();
  });

  it("reports a status it couldn't fetch", () => {
    expect(headline({}, { statusError: "API error: 500" }).detail).toBe("API error: 500");
  });
});

describe("calm detail", () => {
  const history = createDiagnosticsHistory({
    restarts: [{ type: "session_start", ts: 200, session_id: 2 }],
    outages: [{ started_ts: 100, ending: "reconnected", rows_missing: false }],
  });

  it("counts lost connections and restarts in the range", () => {
    expect(calmDetail(history, "in the last 24 hours", false)).toBe(
      "Lost Home Assistant once and restarted once in the last 24 hours.",
    );
  });

  it("doesn't count the restart that began the current run since the last restart", () => {
    expect(calmDetail(history, "since the last restart", true)).toBe(
      "Lost Home Assistant once since the last restart.",
    );
  });

  it("says at least how many restarts there were when the list is full", () => {
    const restarts = Array.from({ length: 500 }, (_, i) => ({ type: "session_start" as const, ts: i, session_id: i }));
    expect(calmDetail(createDiagnosticsHistory({ restarts }), "in the last 7 days", false)).toBe(
      "Restarted at least 500 times in the last 7 days.",
    );
  });

  it("says when neither happened", () => {
    expect(calmDetail(createDiagnosticsHistory(), "in the last hour", false)).toBe(
      "No restarts or lost connections in the last hour.",
    );
  });
});

describe("diagnostics parts", () => {
  it("lists every part it describes, in the order the Config page uses", () => {
    expect([...PART_NAMES].sort()).toEqual(Object.keys(PARTS).sort());
  });
});
