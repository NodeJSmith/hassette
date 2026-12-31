import { describe, expect, it } from "vitest";

import type { TimelineEntry } from "../api/endpoints";
import { createAppRun, createExecution } from "../test/factories";
import { activityRows, foldedStatuses, type RunEntry } from "./app-detail-activity-model";

const name = (id: string) => id;
const FOLDED = foldedStatuses([], "");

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
    const rows = activityRows([run(100), run(96), run(95, { status: "error" }), run(50)], name, FOLDED);

    expect(rows.map((row) => (row.kind === "run" ? row.runs.length : 0))).toEqual([2, 1, 1]);
  });

  it("keeps a row's key as the run it stands for repeats", () => {
    const quick = activityRows([run(100), run(96)], name, FOLDED);
    const folded = (ts: number, count: number): RunEntry => ({
      ...run(ts, { status: "error", error_message: "Boom" }),
      repeats: { count, first_ts: 1 },
    });

    expect(activityRows([run(104), run(100), run(96)], name, FOLDED)[0].key).toBe(quick[0].key);
    expect(activityRows([folded(300, 8)], name, FOLDED)[0].key).toBe(
      activityRows([folded(200, 7)], name, FOLDED)[0].key,
    );
  });

  it("gives a linked run its own row beside the folded one that stands for it", () => {
    const failure = { status: "error" as const, error_message: "Boom" };
    const rows = activityRows(
      [{ ...run(300, failure), repeats: { count: 8, first_ts: 1 } }, run(200, failure)],
      name,
      FOLDED,
    );

    expect(new Set(rows.map((row) => row.key)).size).toBe(2);
  });

  it("keeps a linked run apart from a folded one that failed seconds after it", () => {
    const failure = { status: "error" as const, error_message: "Boom" };
    const rows = activityRows(
      [{ ...run(205, failure), repeats: { count: 8, first_ts: 1 } }, run(200, failure)],
      name,
      FOLDED,
    );

    expect(rows.map((row) => (row.kind === "run" ? row.runs.length : 0))).toEqual([1, 1]);
  });

  it("keeps a failure's key when it happens again", () => {
    const failure = { status: "error" as const, error_message: "Boom" };
    const [once] = activityRows([run(200, failure)], name, FOLDED);
    const [twice] = activityRows([{ ...run(300, failure), repeats: { count: 2, first_ts: 200 } }], name, FOLDED);

    expect(twice.key).toBe(once.key);
  });

  it.each([
    ["a search", foldedStatuses([], "Boom")],
    ["a Show filter without failures", foldedStatuses(["refused"], "")],
  ])("keeps a failure's key when it happens again under %s, which lists them all", (_, folded) => {
    const failure = { status: "error" as const, error_message: "Boom" };
    const [once] = activityRows([run(200, failure)], name, folded);
    const rows = activityRows([run(300, failure), run(200, failure)], name, folded);

    expect(rows.map((row) => row.key)).toContain(once.key);
  });

  it("says how long Hassette was down and that it crashed", () => {
    const [row] = activityRows([restart], name, FOLDED);

    expect(row).toMatchObject({ text: "Hassette restarted", detail: "Down for 48 seconds. Didn't shut down cleanly" });
  });

  it("leaves the first start on record out, which was no restart", () => {
    expect(activityRows([{ ...restart, previous_stopped_at: null }], name, FOLDED)).toEqual([]);
  });

  it("drops the status changes a restart explains, but never a failure", () => {
    const rows = activityRows([appChange(1003, "failed"), appChange(1002, "running"), restart], name, FOLDED);

    expect(rows.map((row) => (row.kind === "note" ? row.text : ""))).toEqual(["The app failed", "Hassette restarted"]);
  });

  it("shows a start that no restart explains", () => {
    expect(activityRows([appChange(5000, "running")], name, FOLDED)).toMatchObject([{ text: "The app started" }]);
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
      FOLDED,
    );

    expect(rows.map((row) => (row.kind === "note" ? row.text : ""))).toEqual([
      "Reconnected to Home Assistant",
      "Lost the connection to Home Assistant",
    ]);
  });
});
