import { describe, expect, it } from "vitest";

import type { Freeze } from "@/api/endpoints";
import { createDiagnosticsHistory } from "@/test/factories";

import { activityEntries } from "./activity-model";

const freeze = (ts: number, duration: number): Freeze => ({ ts, duration_seconds: duration, stack: [] });

const entries = (history: ReturnType<typeof createDiagnosticsHistory>) =>
  activityEntries({ history, counters: [], partOf: () => "App loading", appName: (key) => key });

describe("diagnostics activity", () => {
  it("lists restarts, lost connections and failures newest first, with how long each lasted", () => {
    const listed = entries(
      createDiagnosticsHistory({
        restarts: [{ type: "session_start", ts: 100, session_id: 2, down_seconds: 48, previous_end: "clean" }],
        outages: [
          { started_ts: 300, ending: "still_down", rows_missing: false, cause: "Connection refused" },
          { started_ts: 200, ended_ts: 206, duration_seconds: 6, ending: "reconnected", rows_missing: false },
        ],
        service_failures: [
          {
            service: "FileWatcherService",
            started_ts: 250,
            duration_seconds: 240,
            ending: "recovered",
            status: "failed",
            error: "watch limit reached",
            exception_type: "OSError",
          },
        ],
      }),
    );

    expect(listed.map((entry) => [entry.who, entry.level, entry.text])).toEqual([
      ["Home Assistant", "error", "Lost the connection, and it isn’t back yet"],
      ["App loading", "error", "`FileWatcherService` failed, and didn’t run for 4 minutes"],
      ["Home Assistant", "warning", "Lost the connection for 6 seconds"],
      ["Hassette", "info", "Restarted, and was down for 48 seconds"],
    ]);
    expect(listed[1].detail).toBe("OSError: watch limit reached");
    expect(listed[3].meaning).toBe("Handlers and jobs didn’t run during that time. Stopped normally.");
  });

  it.each([
    ["to the second", 0, 300, "5 minutes"],
    ["when the seconds would round up", 10, 350, "5 minutes"],
    ["when the seconds would round down", 50, 660, "11 minutes"],
  ])("gives the length between the clock times the headline shows, %s", (_, from, to, length) => {
    const listed = entries(
      createDiagnosticsHistory({
        restarts: [{ type: "session_start", ts: to, session_id: 2, down_seconds: to - from }],
        outages: [
          { started_ts: from, ended_ts: to, duration_seconds: to - from, ending: "reconnected", rows_missing: false },
        ],
      }),
    );
    expect(listed.map((entry) => entry.text)).toEqual([
      `Restarted, and was down for ${length}`,
      `Lost the connection for ${length}`,
    ]);
  });

  it("says Hassette was down without a length when that wasn't recorded", () => {
    const [entry] = entries(
      createDiagnosticsHistory({
        restarts: [{ type: "session_start", ts: 100, session_id: 2, down_seconds: null, previous_end: "clean" }],
      }),
    );

    expect(entry.text).not.toContain("down for");
    expect(entry.meaning).toContain("while Hassette was down.");
  });

  it("measures an outage with no recorded end by its length", () => {
    const [entry] = entries(
      createDiagnosticsHistory({
        outages: [{ started_ts: 0, duration_seconds: 300, ending: "reconnected", rows_missing: false }],
      }),
    );

    expect(entry.text).toBe("Lost the connection for 5 minutes");
  });

  it("lists a freeze only when it lasted a second or longer", () => {
    const listed = entries(
      createDiagnosticsHistory({ freezes: [freeze(100, 0.4), freeze(200, 1.4)], freeze_count: 2 }),
    );

    expect(listed.map((entry) => entry.text)).toEqual(["Froze for 1.4 seconds"]);
  });

  it("says a length isn't known when a row of the outage was lost", () => {
    const [entry] = entries(
      createDiagnosticsHistory({ outages: [{ started_ts: 100, ending: "reconnected", rows_missing: true }] }),
    );

    expect(entry.text).toBe("Lost the connection");
    expect(entry.meaning).toContain("wasn’t recorded");
  });
});
