import { describe, expect, it } from "vitest";

import type { AppActivity } from "../api/endpoints";
import type { LiveAppStatus } from "../state/store";
import {
  createApiWrite,
  createAppActivityStats,
  createAppGridEntry,
  createAppRun,
  createExecution,
  createInstance,
} from "../test/factories";
import { compareProblems, groupOf, headlineFor, runHref, runUnknown, toAppItem } from "./apps-model";

const NO_LIVE: LiveAppStatus = { instances: {}, apps: {} };
const RANGE = "in the last 24 hours";
/** Noon, local time, so a run an hour or a day earlier stays on the expected calendar day. */
const NOW_MS = new Date(2026, 5, 15, 12).getTime();
const HOUR_AGO = NOW_MS / 1000 - 3600;

const run = (start: number, executionId = "run-1") =>
  createAppRun({ execution: createExecution("handler", { execution_start_ts: start, execution_id: executionId }) });

const item = (activity: Partial<AppActivity> = {}, app: Parameters<typeof createAppGridEntry>[0] = {}) =>
  toAppItem(createAppGridEntry({ ...app, activity }), NO_LIVE);

const refused: Partial<AppActivity> = {
  refused_calls: {
    count: 2,
    latest: {
      call: createApiWrite({ outcome: "rejected" }),
      handler: { kind: "handler", id: 7, name: "water", handler_method: "water", instance_name: "inst_0" },
    },
    instances: ["inst_0"],
  },
};

const failed: Partial<AppActivity> = {
  stats: createAppActivityStats({ total_errors: 1 }),
};

describe("toAppItem", () => {
  it("has no problem for a running app with nothing wrong", () => {
    expect(item().problem).toBeNull();
  });

  it("links a refused call's problem to the run that made it", () => {
    const { problem } = item(refused);
    expect(problem?.tone).toBe("warn");
    expect(problem?.flags.map((flag) => flag.text)).toEqual(["2 calls refused"]);
    expect(problem?.href).toBe("/apps/test_app/handlers/listener/7/exec/run-1");
  });

  it("leads with the failure and still flags the refused calls", () => {
    const { problem } = item({ ...refused, ...failed });
    expect(problem?.tone).toBe("bad");
    expect(problem?.detail.kind).toBe("failed_run");
    expect(problem?.flags.map((flag) => flag.text)).toEqual(["1 run failed", "2 calls refused"]);
  });

  it("names the one instance that didn't start", () => {
    const instances = [
      createInstance({ instance_name: "porch", status: "running" }),
      createInstance({ instance_name: "back", status: "failed", error_type: "OSError", error_message: "refused" }),
    ];
    const { problem } = item({}, { app: { status: "degraded", instances } });
    expect(problem?.detail).toEqual({
      kind: "not_started",
      instance: "back",
      errorType: "OSError",
      message: "refused",
    });
  });

  it.each(["stopped", "disabled"] as const)("has no problem for what a %s app did before", (status) => {
    const stopped = item({ ...refused, ...failed }, { app: { status } });
    expect(stopped.problem).toBeNull();
    expect(stopped.earlier).toEqual(["1 run failed", "2 calls refused"]);
    expect(groupOf(stopped, "action", NOW_MS)).toBe("Not running");
    expect(headlineFor([item(), stopped], RANGE)).toEqual({
      tone: "good",
      title: "No apps have problems.",
      detail: "1 app is running. 1 is stopped. 1 had failures or refused calls before being stopped.",
    });
  });

  it("drops a problem only when every instance that had it is stopped", () => {
    const instances = [
      createInstance({ instance_name: "porch", status: "running" }),
      createInstance({ instance_name: "back", status: "stopped" }),
    ];
    const withFailuresIn = (...failed_instances: string[]) =>
      item({ ...failed, last_error: { error: null, failed_instances } }, { app: { status: "running", instances } });
    expect(withFailuresIn("back").problem).toBeNull();
    expect(withFailuresIn("back").earlier).toEqual(["1 run failed"]);
    expect(withFailuresIn("back", "porch").problem?.detail.kind).toBe("failed_run");
  });

  it("marks an app unchecked when a part couldn't be read", () => {
    expect(item({ refused_calls: null }).unchecked).toBe(true);
  });
});

describe("headlineFor", () => {
  it("is green when nothing failed, and counts stopped apps", () => {
    const stopped = item({}, { app: { status: "stopped" } });
    expect(headlineFor([item(), stopped], RANGE)).toEqual({
      tone: "good",
      title: "No apps have problems.",
      detail: "1 app is running, with no failures or refused calls in the last 24 hours. 1 is stopped.",
    });
  });

  it("is amber for refused calls alone and red once something failed", () => {
    expect(headlineFor([item(refused), item()], RANGE)).toMatchObject({
      tone: "warn",
      title: "1 app has problems.",
    });
    expect(headlineFor([item(refused), item(failed)], RANGE)).toMatchObject({
      tone: "bad",
      title: "2 apps have problems.",
    });
  });

  it("doesn't claim a clean range when activity couldn't be read", () => {
    expect(headlineFor([item({ stats: null })], RANGE)).toMatchObject({
      tone: "warn",
      title: "Couldn't check every app.",
    });
  });
});

describe("ordering and groups", () => {
  it("puts failures before refused calls", () => {
    expect([item(refused), item(failed)].sort(compareProblems).map((i) => i.problem?.tone)).toEqual(["bad", "warn"]);
  });

  it("separates apps that only ran from apps that acted in the last-action view", () => {
    const ranOnly = item({ newest_run: { run: run(HOUR_AGO) } });
    expect(groupOf(ranOnly, "action", NOW_MS)).toBe("Ran, but made no calls");
    expect(groupOf(ranOnly, "recent", NOW_MS)).toBe("Today");
  });

  it("groups by the day of the run the view describes", () => {
    const both = item({
      newest_run: { run: run(HOUR_AGO) },
      last_action: { run: run(HOUR_AGO - 86_400, "run-2") },
    });
    expect(groupOf(both, "action", NOW_MS)).toBe("Yesterday");
    expect(groupOf(both, "recent", NOW_MS)).toBe("Today");
  });

  it("doesn't say an app made no calls when its last action couldn't be read", () => {
    const unread = item({ newest_run: { run: run(HOUR_AGO) }, last_action: null });
    expect(groupOf(unread, "action", NOW_MS)).toBe("Today");
    expect(runUnknown(item({ newest_run: null }), "recent")).toBe(true);
  });

  it("puts apps with no runs, then stopped apps, in their own groups", () => {
    expect(groupOf(item(), "action", NOW_MS)).toBe("No runs recorded");
    expect(groupOf(item({}, { app: { status: "disabled" } }), "action", NOW_MS)).toBe("Not running");
  });

  it("links a row to the run it describes", () => {
    expect(runHref(item(), run(HOUR_AGO))).toBe("/apps/test_app/handlers/listener/1/exec/run-1");
    expect(runHref(item(), null)).toBe("/apps/test_app");
  });
});
