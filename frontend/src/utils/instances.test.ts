import { describe, expect, it } from "vitest";

import { type ActionPlanInput, type InstanceState, planActions, shortState, stateSentence } from "./instances";

function instance(name: string, status: InstanceState["status"] = "running", more: Partial<InstanceState> = {}) {
  return { name, status, needsRestart: false, inConfig: true, ...more };
}

const APP: Omit<ActionPlanInput, "instances" | "status"> = {
  appKey: "lights",
  picked: undefined,
  several: true,
  blocked: false,
  removed: false,
};

function labels(input: Partial<ActionPlanInput> & Pick<ActionPlanInput, "instances">): string[] {
  return planActions({ ...APP, status: "running", ...input }).map((action) => action.label);
}

const MIXED = [instance("kitchen", "stopped"), instance("hall"), instance("porch", "failed")];

describe("planActions with every instance shown", () => {
  it("says the scope on Reload and Stop", () => {
    expect(labels({ instances: [instance("a"), instance("b"), instance("c")] })).toEqual([
      "Reload all 3",
      "Stop all 3",
    ]);
  });

  it("offers Start for the ones not running, and only those", () => {
    expect(labels({ instances: MIXED })).toEqual(["Start 2 not running", "Reload 2 not stopped", "Stop all 3"]);
    const [start] = planActions({ ...APP, status: "degraded", instances: MIXED });
    expect(start.ariaLabel).toBe("Start kitchen and porch");
    expect(start.instance).toBeUndefined();
  });

  it("asks for a single stopped instance by name", () => {
    const [start] = planActions({
      ...APP,
      status: "running",
      instances: [instance("kitchen", "stopped"), instance("hall")],
    });
    expect([start.label, start.instance]).toEqual(["Start kitchen", "kitchen"]);
  });

  it("starts them all when none is running", () => {
    expect(labels({ instances: [instance("a", "stopped"), instance("b", "stopped")] })).toEqual(["Start all 2"]);
  });

  it("offers no Start for an instance that needs a restart, or a blocked app", () => {
    const stuck = [instance("a", "stopped", { needsRestart: true }), instance("b")];
    expect(labels({ instances: stuck })).toEqual(["Reload b", "Stop all 2"]);
    expect(labels({ instances: MIXED, blocked: true })).toEqual(["Stop all 3"]);
  });

  it("reloads without asking, counting only the instances it will reload", () => {
    const reload = planActions({ ...APP, status: "degraded", instances: MIXED }).find((a) => a.action === "reload");
    expect([reload?.label, reload?.ariaLabel, reload?.instance, reload?.confirm]).toEqual([
      "Reload 2 not stopped",
      "Reload hall and porch",
      undefined,
      undefined,
    ]);
  });

  it("asks for one instance by name when the others are stopped", () => {
    const instances = [instance("a", "stopped"), instance("b")];
    const reload = planActions({ ...APP, status: "running", instances }).find((a) => a.action === "reload");
    expect([reload?.label, reload?.instance]).toEqual(["Reload b", "b"]);
  });

  it("names what a stop will stop", () => {
    const stop = planActions({ ...APP, status: "degraded", instances: MIXED }).find((a) => a.action === "stop");
    expect(stop?.confirm?.body).toBe(
      "Stops hall. kitchen and porch aren't running. Stopped instances stay stopped until started.",
    );
  });

  it("keeps Stop and Reload for a degraded app whose live instance is still starting", () => {
    const instances = [instance("a", "failed"), instance("b", "starting")];
    expect(labels({ instances, status: "degraded" })).toEqual(["Start a", "Reload all 2", "Stop all 2"]);
  });

  it("offers nothing for a removed app", () => {
    expect(labels({ instances: MIXED, removed: true })).toEqual([]);
  });
});

describe("planActions with one instance picked", () => {
  it("names it, and offers what its own state allows", () => {
    const actions = planActions({ ...APP, status: "stopped", instances: MIXED, picked: "kitchen" });
    expect(actions.map((a) => [a.ariaLabel, a.instance])).toEqual([["Start instance 'kitchen'", "kitchen"]]);
  });

  it("only stops one that left the config", () => {
    const instances = [instance("a"), instance("old", "running", { inConfig: false })];
    expect(labels({ instances, picked: "old" })).toEqual(["Stop"]);
  });
});

describe("words for an instance", () => {
  it("says nothing for a running one", () => {
    expect(shortState(instance("a"))).toBeNull();
  });

  it("says what another is doing", () => {
    expect(shortState(instance("a", "not_started"))).toBe("not started");
    expect(stateSentence(instance("a", "stopped"))).toBe("a is stopped.");
    expect(stateSentence(instance("a", "failed", { needsRestart: true }))).toBe("a needs a Hassette restart.");
  });
});
