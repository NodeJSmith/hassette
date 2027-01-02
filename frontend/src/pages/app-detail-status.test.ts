import { describe, expect, it } from "vitest";

import type { TimelineEntry } from "../api/endpoints";
import { appStatusKey } from "../state/store";
import { createAppSummary, createInstance } from "../test/factories";
import { appState, notWorkingOf, statusText, stoppedReason } from "./app-detail-status";

const NOW_MS = new Date(2026, 11, 29, 16, 16).getTime();
const LIVE = { apps: {}, instances: {} };
const manifest = createAppSummary({ instances: [createInstance({ instance_name: "inst_0", status: "running" })] });

function startedAt(date: Date): TimelineEntry {
  return {
    type: "app",
    ts: date.getTime() / 1000,
    app_key: "test_app",
    instance_name: "inst_0",
    to_status: "running",
  };
}

const text = (changes: TimelineEntry[]) => statusText(manifest, appState(manifest, undefined, LIVE), changes, NOW_MS);

describe("statusText", () => {
  it.each([
    [new Date(2026, 11, 29, 3, 12), "Running since today at 3:12 AM"],
    [new Date(2026, 11, 28, 21, 0), "Running since yesterday at 9:00 PM"],
    [new Date(2026, 11, 24, 17, 10), "Running since Dec 24 at 5:10 PM"],
  ])("says when the app started, however long ago", (date, expected) => {
    expect(text([startedAt(date)])).toBe(expected);
  });

  it("claims no start time when none is on record", () => {
    expect(text([])).toBe("Running");
  });
});

describe("statusText of several instances", () => {
  it("says where a disabled app that was started by hand is turned off", () => {
    const instances = ["a", "b"].map((instance_name) => createInstance({ instance_name, status: "running" }));
    const off = createAppSummary({ enabled: false, status: "running", instances });
    expect(statusText(off, appState(off, undefined, LIVE), [], NOW_MS)).toBe(
      "All 2 running. Turned off in the config.",
    );
  });
});

describe("stoppedReason", () => {
  const off = (status: "disabled" | "running" | "failed") =>
    createAppSummary({
      enabled: false,
      status,
      instances:
        status === "disabled" ? [] : ["a", "b"].map((instance_name) => createInstance({ instance_name, status })),
    });

  it("says a disabled app is turned off", () => {
    expect(stoppedReason(off("disabled"), appState(off("disabled"), undefined, LIVE))).toBe(
      "Turned off in the config.",
    );
  });

  it.each(["running", "failed"] as const)("gives no reason for a disabled app that is %s", (status) => {
    expect(stoppedReason(off(status), appState(off(status), undefined, LIVE))).toBeNull();
  });
});

describe("an app that only_apps leaves out", () => {
  const leftOut = createAppSummary({
    status: "blocked",
    block_reason: "only_app",
    instances: [createInstance({ status: "stopped" })],
  });
  const state = appState(leftOut, undefined, LIVE);

  it("is stopped rather than broken, and says why", () => {
    expect(notWorkingOf(leftOut, state, LIVE)).toBeNull();
    expect(stoppedReason(leftOut, state)).toBe("Left out by only_apps or --app.");
  });
});

describe("notWorkingOf", () => {
  const failed = createAppSummary({
    status: "failed",
    instances: [
      createInstance({ instance_name: "inst_0", status: "failed", error_message: "boom", error_type: "ValueError" }),
    ],
  });

  it("carries the failed instance's error type with its message", () => {
    expect(notWorkingOf(failed, appState(failed, undefined, LIVE), LIVE)).toMatchObject({
      message: "boom",
      errorType: "ValueError",
    });
  });

  it("takes both from a newer live change", () => {
    const live = {
      apps: {},
      instances: {
        [appStatusKey(failed.app_key, "inst_0")]: {
          instance_name: "inst_0",
          status: "failed" as const,
          status_revision: failed.status_revision + 1,
          exception: "no such entity",
          exception_type: "KeyError",
        },
      },
    };
    expect(notWorkingOf(failed, appState(failed, undefined, live), live)).toMatchObject({
      message: "no such entity",
      errorType: "KeyError",
    });
  });
});
