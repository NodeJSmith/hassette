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
import { compareApps, hasState, headlineFor, problemTone, toAppItem } from "./apps-model";

const NO_LIVE: LiveAppStatus = { instances: {}, apps: {} };

const runBy = (instanceName: string, executionId: string) =>
  createAppRun({
    execution: createExecution("handler", { execution_id: executionId }),
    handler: { kind: "handler", id: 1, name: "h", handler_method: "h", instance_name: instanceName },
  });

const errorBy = (instanceName: string, failureCount: number) => ({
  error_message: "boom",
  error_type: "ValueError",
  ts: 1000,
  handler: { kind: "handler" as const, id: 1, name: "h", handler_method: "h", instance_name: instanceName },
  failure_count: failureCount,
});

const refusedBy = (instanceName: string, count: number) => ({
  call: createApiWrite({ outcome: "rejected", instance_name: instanceName }),
  handler: { kind: "handler" as const, id: 7, name: "w", handler_method: "w", instance_name: instanceName },
  count,
});

const item = (activity: Partial<AppActivity> = {}, app: Parameters<typeof createAppGridEntry>[0] = {}) =>
  toAppItem(createAppGridEntry({ ...app, activity }), NO_LIVE);

const refused: Partial<AppActivity> = {
  refused_calls: { count: 2, latest: refusedBy("inst_0", 2), instances: ["inst_0"], other_instances: [] },
};
const failed: Partial<AppActivity> = {
  last_error: { error: errorBy("inst_0", 3), failed_instances: ["inst_0"], other_instances: [] },
};
const flagsOf = (line: { problem: { flags: { text: string }[] } | null }) =>
  line.problem?.flags.map((flag) => flag.text) ?? [];

const PORCH_AND_BACK = {
  app: {
    instances: [
      createInstance({ instance_name: "porch" }),
      createInstance({ instance_name: "back", status: "stopped" }),
    ],
  },
};

const LEFT_OUT = { app: { status: "blocked" as const, block_reason: "only_app" } };

describe("an app with one instance", () => {
  it("is running when nothing is wrong", () => {
    expect(item().line).toMatchObject({ state: "running", label: "Running", problem: null, href: "/apps/test_app" });
    expect(item().instances).toEqual([]);
  });

  it("links a refused call's problem to the run that made it", () => {
    const { line } = item(refused);
    expect(line.problem?.tone).toBe("warn");
    expect(flagsOf(line)).toEqual(["2 calls refused"]);
    expect(line.href).toBe("/apps/test_app/handlers/listener/7/exec/run-1");
  });

  it("leads with the failure and still flags the refused calls", () => {
    const { line } = item({ ...refused, ...failed });
    expect(line.problem?.tone).toBe("bad");
    expect(line.problem?.detail.kind).toBe("failed_run");
    expect(flagsOf(line)).toEqual(["3 runs failed", "2 calls refused"]);
  });

  it("counts failures from the totals when the errors couldn't be read", () => {
    const { line } = item({ last_error: null, stats: createAppActivityStats({ total_errors: 4 }) });
    expect(flagsOf(line)).toEqual(["4 runs failed"]);
  });

  it.each(["stopped", "disabled"] as const)("has no problem for what a %s app did before", (status) => {
    const { line } = item({ ...refused, ...failed }, { app: { status } });
    expect(line).toMatchObject({ state: "stopped", problem: null, earlier: ["3 runs failed", "2 calls refused"] });
  });

  it("prefers the last action over a newer run that made no calls", () => {
    const acted = { run: runBy("inst_0", "acted"), other_instances: [] };
    const idle = { run: runBy("inst_0", "idle"), other_instances: [] };
    expect(item({ last_action: acted, newest_run: idle }).line.href).toBe(
      "/apps/test_app/handlers/listener/1/exec/acted",
    );
    expect(item({ newest_run: idle }).line).toMatchObject({ runUnknown: false, run: idle.run });
    expect(item({ last_action: null, newest_run: idle }).line).toMatchObject({ runUnknown: true, run: idle.run });
  });

  it("counts an app that only_apps leaves out as stopped, not as a problem", () => {
    const { line } = item(failed, LEFT_OUT);
    expect(line).toMatchObject({ state: "stopped", leftOut: true, problem: null, earlier: ["3 runs failed"] });
  });

  it("still says a left-out app needs a restart", () => {
    const flag = { reason: "still running", flagged_at: 1000 };
    const instances = [createInstance({ status: "stopped", needs_restart: flag })];
    const { line } = item({}, { app: { ...LEFT_OUT.app, instances } });
    expect(line).toMatchObject({ state: "problems", leftOut: false });
    expect(flagsOf(line)).toEqual(["Needs restart"]);
  });

  it("says an app blocked for any other reason is a problem", () => {
    expect(flagsOf(item({}, { app: { status: "blocked", block_reason: "other" } }).line)).toEqual(["Blocked"]);
  });
});

describe("an app with several instances", () => {
  it("gives each instance its own run, failures and refused calls", () => {
    const { line, instances } = item(
      {
        last_action: { run: runBy("back", "b"), other_instances: [runBy("porch", "p")] },
        last_error: {
          error: errorBy("back", 1),
          failed_instances: ["back", "porch"],
          other_instances: [errorBy("porch", 5)],
        },
        refused_calls: { count: 1, latest: refusedBy("porch", 1), instances: ["porch"], other_instances: [] },
      },
      PORCH_AND_BACK,
    );
    const [porch, back] = instances;
    expect(line).toMatchObject({ state: "problems", label: "1 of 2 running", problem: null });
    expect(flagsOf(porch)).toEqual(["5 runs failed", "1 call refused"]);
    expect(porch.run?.execution.execution_id).toBe("p");
    expect(porch.href).toBe("/apps/test_app/handlers/listener/1?instance=porch");
    expect(back).toMatchObject({ state: "stopped", problem: null, earlier: ["1 run failed"] });
  });

  it("names the one that didn't start", () => {
    const instances = [
      createInstance({ instance_name: "porch" }),
      createInstance({ instance_name: "back", status: "failed", error_type: "OSError", error_message: "refused" }),
    ];
    const app = item({}, { app: { status: "degraded", instances } });
    expect(app.instances[1].problem?.detail).toEqual({ kind: "not_started", errorType: "OSError", message: "refused" });
    expect(headlineFor([app]).problems).toEqual([
      { appKey: "test_app", name: "Test App", href: "/apps/test_app?instance=back", what: "back: Didn't start" },
    ]);
  });

  it("puts a failure of an instance that was since renamed on the app's own line", () => {
    const app = item(
      { last_error: { error: errorBy("old_name", 2), failed_instances: ["old_name"], other_instances: [] } },
      PORCH_AND_BACK,
    );
    expect(flagsOf(app.line)).toEqual(["2 runs failed"]);
    expect(app.instances.map((line) => line.state)).toEqual(["running", "stopped"]);
    expect(problemTone(app)).toBe("bad");
  });

  it("has every status its instances have, and sorts by the worst", () => {
    const app = item({}, PORCH_AND_BACK);
    expect([hasState(app, "problems"), hasState(app, "running"), hasState(app, "stopped")]).toEqual([
      false,
      true,
      true,
    ]);
    expect(app.line.state).toBe("running");
  });

  it("says once that only_apps leaves it out", () => {
    const instances = ["porch", "back"].map((name) => createInstance({ instance_name: name, status: "stopped" }));
    const app = item({}, { app: { ...LEFT_OUT.app, instances } });
    expect(app.line).toMatchObject({ state: "stopped", label: "Blocked", leftOut: true });
    expect(app.instances.map((line) => line.leftOut)).toEqual([false, false]);
  });

  it("counts a left-out app once when one of its instances needs a restart", () => {
    const flag = { reason: "still running", flagged_at: 1000 };
    const instances = [
      createInstance({ instance_name: "porch", status: "stopped", needs_restart: flag }),
      createInstance({ instance_name: "back", status: "stopped" }),
    ];
    const app = item({}, { app: { ...LEFT_OUT.app, instances } });
    expect(app.line).toMatchObject({ state: "problems", leftOut: false });
    expect(headlineFor([app, item({}, { app: { status: "stopped" } })])).toMatchObject({
      title: "1 app has problems.",
      detail: "1 stopped.",
    });
  });

  it("says stopped once for an app stopped as a whole", () => {
    const instances = ["porch", "back"].map((name) => createInstance({ instance_name: name, status: "stopped" }));
    expect(item({}, { app: { status: "stopped", instances } }).line).toMatchObject({
      state: "stopped",
      label: "Stopped",
    });
  });
});

describe("headlineFor", () => {
  const stopped = item({}, { app: { status: "stopped" } });

  it("is green when nothing failed, and counts stopped apps", () => {
    expect(headlineFor([item(), stopped])).toEqual({
      tone: "good",
      title: "No apps have problems.",
      problems: [],
      detail: "1 running, 1 stopped.",
    });
  });

  it("is amber for refused calls alone and red once something failed", () => {
    expect(headlineFor([item(refused), item()])).toMatchObject({
      tone: "warn",
      title: "1 app has problems.",
      detail: "1 more running.",
    });
    expect(headlineFor([item(refused), item(failed)])).toMatchObject({ tone: "bad", title: "2 apps have problems." });
  });

  it("counts the apps only_apps leaves out apart from the stopped ones", () => {
    expect(headlineFor([item(), stopped, item({}, LEFT_OUT), item({}, LEFT_OUT)], [])).toMatchObject({
      tone: "good",
      detail: "1 running, 1 stopped, 2 left out by only_apps.",
    });
  });

  it("doesn't claim there are no problems when history was lost, or that couldn't be checked", () => {
    const lost = [{ name: "Runs not saved", count: 3 }];
    expect(headlineFor([item()], lost)).toMatchObject({
      tone: "warn",
      title: "No problems found.",
      detail: "1 running. Some history was lost, so a failure or refused call may be missing.",
    });
    expect(headlineFor([item(failed)], lost)).toMatchObject({ tone: "bad", title: "1 app has problems." });
    expect(headlineFor([item()], null)).toMatchObject({ tone: "warn", title: "Couldn't check every app." });
  });

  it("doesn't claim all is well when activity couldn't be read", () => {
    expect(headlineFor([item({ stats: null })])).toMatchObject({ tone: "warn", title: "Couldn't check every app." });
  });
});

describe("compareApps", () => {
  it("sorts by name, or by status and then name", () => {
    const named = (name: string, activity: Partial<AppActivity>, status: "running" | "stopped" = "running") =>
      item(activity, { app: { display_name: name, status } });
    const apps = [named("d", {}), named("c", failed), named("a", {}, "stopped"), named("b", {})];
    const order = (sort: "name" | "status") => [...apps].sort(compareApps(sort)).map((app) => app.name);
    expect(order("name")).toEqual(["a", "b", "c", "d"]);
    expect(order("status")).toEqual(["c", "b", "d", "a"]);
  });
});
