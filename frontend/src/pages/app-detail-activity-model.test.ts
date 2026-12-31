import { describe, expect, it } from "vitest";

import type { TimelineEntry } from "../api/endpoints";
import { createAppRun, createExecution } from "../test/factories";
import { activityRows, findOpened, openedRow, type RunEntry } from "./app-detail-activity-model";

const name = (id: string) => id;

function run(ts: number, overrides: Partial<Parameters<typeof createExecution>[1]> = {}): RunEntry {
  return {
    type: "run",
    ts,
    app_key: "test_app",
    instance_name: "inst_0",
    run: createAppRun({
      execution: createExecution("handler", { execution_id: `run-${ts}`, execution_start_ts: ts, ...overrides }),
    }),
  };
}

const restart: TimelineEntry = {
  type: "session_start",
  ts: 1000,
  session_id: 2,
  previous_stopped_at: 950,
  previous_end: "unclean",
  down_seconds: 48,
};

function appChange(ts: number, to: "running" | "failed"): TimelineEntry {
  return { type: "app", ts, app_key: "test_app", instance_name: "inst_0", to_status: to };
}

describe("activityRows", () => {
  it("groups quick repeats of the same run, and not runs that ended differently or far apart", () => {
    const rows = activityRows([run(100), run(96), run(95, { status: "error" }), run(50)], name);

    expect(rows.map((row) => (row.kind === "run" ? row.runs.length : 0))).toEqual([2, 1, 1]);
  });

  it("keeps a row's key as the run it stands for repeats", () => {
    const quick = activityRows([run(100), run(96)], name);
    const folded = (ts: number, count: number): RunEntry => ({
      ...run(ts, { status: "error", error_message: "Boom" }),
      repeats: { count, first_ts: 1 },
    });

    expect(activityRows([run(104), run(100), run(96)], name)[0].key).toBe(quick[0].key);
    expect(activityRows([folded(300, 8)], name)[0].key).toBe(activityRows([folded(200, 7)], name)[0].key);
  });

  it("gives a linked run its own row beside the folded one that stands for it", () => {
    const failure = { status: "error" as const, error_message: "Boom" };
    const rows = activityRows([{ ...run(300, failure), repeats: { count: 8, first_ts: 1 } }, run(200, failure)], name);

    expect(new Set(rows.map((row) => row.key)).size).toBe(2);
  });

  it("keeps a linked run apart from a folded one that failed seconds before it", () => {
    const failure = { status: "error" as const, error_message: "Boom" };
    const rows = activityRows([run(205, failure), { ...run(200, failure), repeats: { count: 8, first_ts: 1 } }], name);

    expect(rows.map((row) => (row.kind === "run" ? row.runs.length : 0))).toEqual([1, 1]);
  });

  it("keeps a linked run apart from a folded one that failed seconds after it", () => {
    const failure = { status: "error" as const, error_message: "Boom" };
    const rows = activityRows([{ ...run(205, failure), repeats: { count: 8, first_ts: 1 } }, run(200, failure)], name);

    expect(rows.map((row) => (row.kind === "run" ? row.runs.length : 0))).toEqual([1, 1]);
  });

  it("says how long Hassette was down and that it crashed", () => {
    const [row] = activityRows([restart], name);

    expect(row).toMatchObject({ text: "Hassette restarted", detail: "Down for 48 seconds. Didn't shut down cleanly" });
  });

  it("leaves the first start on record out, which was no restart", () => {
    expect(activityRows([{ ...restart, previous_stopped_at: null }], name)).toEqual([]);
  });

  it("drops the status changes a restart explains, but never a failure", () => {
    const rows = activityRows([appChange(1003, "failed"), appChange(1002, "running"), restart], name);

    expect(rows.map((row) => (row.kind === "note" ? row.text : ""))).toEqual(["The app failed", "Hassette restarted"]);
  });

  it("shows a start that no restart explains", () => {
    expect(activityRows([appChange(5000, "running")], name)).toMatchObject([{ text: "The app started" }]);
  });

  it("lists losing a connection once, not each failed reconnect", () => {
    const connection = (ts: number, from: "connected" | "connecting", to: "disconnected" | "connected") =>
      ({ type: "connection", ts, from_status: from, to_status: to }) as const;

    const rows = activityRows(
      [
        connection(30, "connecting", "connected"),
        connection(20, "connecting", "disconnected"),
        connection(10, "connected", "disconnected"),
      ],
      name,
    );

    expect(rows.map((row) => (row.kind === "note" ? row.text : ""))).toEqual([
      "Reconnected to Home Assistant",
      "Lost the connection to Home Assistant",
    ]);
  });
});

describe("findOpened", () => {
  const failure = { status: "error" as const, error_message: "Boom" };
  const folded = (ts: number, count: number) => ({ ...run(ts, failure), repeats: { count, first_ts: 1 } });
  /** Opens the row at `at` in one list, and returns the run times of the row that's open in the next. */
  function reopened(before: TimelineEntry[], at: number, after: TimelineEntry[]): number[] {
    const opened = openedRow(activityRows(before, name)[at], { since: null, folded: true });
    const rows = activityRows(after, name);
    const key = findOpened(rows, opened);
    return rows.flatMap((row) => (row.key === key && row.kind === "run" ? row.runs.map((entry) => entry.ts) : []));
  }

  it.each<[string, TimelineEntry[], number, TimelineEntry[], number[]]>([
    ["a failure happens again and is folded", [run(200, failure)], 0, [folded(300, 2)], [300]],
    ["a folded failure happens again", [folded(300, 2)], 0, [folded(400, 3)], [400]],
    [
      "a failure happens again in a list that isn't folded",
      [run(200, failure)],
      0,
      [run(300, failure), run(200, failure)],
      [200],
    ],
    ["a failure repeats within seconds", [run(200, failure)], 0, [run(205, failure), run(200, failure)], [205, 200]],
    [
      "older failures load",
      [run(300, failure), run(200, failure)],
      1,
      [run(300, failure), run(200, failure), run(100, failure)],
      [200],
    ],
    ["a search lists the folded ones", [folded(300, 2)], 0, [run(300, failure), run(200, failure)], [300]],
    ["clearing a search folds them", [run(300, failure), run(200, failure)], 1, [folded(300, 2)], [300]],
    [
      "a linked run stays beside the folded one",
      [folded(300, 2), run(200, failure)],
      1,
      [folded(400, 3), run(200, failure)],
      [200],
    ],
    ["its group of quick repeats splits", [run(100), run(96)], 0, [run(108), run(100), run(96)], [108, 100]],
    ["its run isn't listed any more", [run(200)], 0, [run(300)], []],
  ])("keeps the opened run's row open when %s", (_, before, at, after, expected) => {
    expect(reopened(before, at, after)).toEqual(expected);
  });
});

describe("openedRow", () => {
  it("opens a row that isn't a run by its key alone", () => {
    const [row] = activityRows([restart], name);

    expect(openedRow(row, { since: null, folded: true })).toEqual({
      key: row.key,
      run: null,
      failure: null,
      shown: null,
    });
  });

  it("doesn't number a run from a search, whose list has only the matches", () => {
    const [row] = activityRows([run(100, { status: "error" })], name);

    expect(openedRow(row, { since: null, folded: false }).shown?.nth).toBeNull();
    expect(openedRow(row, { since: null, folded: true }).shown?.nth).toBe(1);
  });
});
