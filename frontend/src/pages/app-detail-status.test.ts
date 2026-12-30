import { describe, expect, it } from "vitest";

import type { TimelineEntry } from "../api/endpoints";
import { createAppSummary, createInstance } from "../test/factories";
import { appState, statusText } from "./app-detail-status";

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
