import { describe, expect, it } from "vitest";

import type { TimelineEntry } from "../api/endpoints";
import { createApiWrite, createAppRun, createExecution } from "../test/factories";
import { sentenceText } from "../utils/run-description";
import type { RunEntry } from "./app-detail-activity-model";
import { headlineFor, type HeadlineInput, problemFrom } from "./app-detail-model";

const name = (id: string) => (id === "valve.greenhouse" ? "Greenhouse valve" : id);
const NOW_MS = new Date(2026, 11, 29, 16, 16).getTime();
const TS = new Date(2026, 11, 29, 10, 5, 33).getTime() / 1000;

function entry(overrides: Parameters<typeof createExecution>[1], calls: ReturnType<typeof createApiWrite>[] = []) {
  return {
    type: "run",
    ts: TS,
    app_key: "plants",
    instance_name: "inst_0",
    run: createAppRun({
      execution: createExecution("handler", { execution_start_ts: TS, ...overrides }),
      handler: { kind: "handler", id: 1, name: "water", handler_method: "plants.Plants.water_if_dry" },
      calls,
      call_count: calls.length,
    }),
  } satisfies RunEntry;
}

const headline = (input: Partial<HeadlineInput>) =>
  headlineFor(
    {
      notWorking: null,
      problem: null,
      runs: null,
      lastRun: null,
      stopped: null,
      range: "in the last 24 hours",
      removedBefore: null,
      mayBeMissing: false,
      ...input,
    },
    name,
    NOW_MS,
  );

const rejected = createApiWrite({
  operation: "valve.open_valve",
  target: { entity_id: ["valve.greenhouse"] },
  outcome: "rejected",
  error_message: "Device is offline",
  sent_ts: TS,
});

describe("headlineFor", () => {
  it("names the type of the error that stopped it from starting", () => {
    const text = headline({ notWorking: { title: "Didn't start.", message: "boom", errorType: "ValueError" } });
    expect(text.detail).toEqual([{ code: "ValueError" }, ": boom."]);
  });

  it("puts an app that isn't working before anything it ran", () => {
    const text = headline({ notWorking: { title: "Didn't start.", message: "boom" } });

    expect(text).toMatchObject({ tone: "bad", title: "Didn't start." });
    expect(sentenceText(text.detail)).toBe("boom.");
  });

  it("names the failed handler, when, and what it raised", () => {
    const failed = entry({ status: "error", error_type: "KeyError", error_message: "lamp" });

    const text = headline({ problem: { kind: "failed", entry: failed }, runs: { total: 9, failed: 3 } });

    expect(text.title).toBe("water_if_dry failed at 10:05:33 AM.");
    expect(sentenceText(text.detail)).toBe("KeyError: lamp.");
    expect(text.count).toBe("3 of 9 runs failed.");
  });

  it("says a run that took too long timed out", () => {
    const text = headline({ problem: { kind: "failed", entry: entry({ status: "timed_out" }) }, stopped: "Stopped." });

    expect(sentenceText(text.detail)).toContain("water_if_dry timed out at 10:05:33 AM.");
  });

  it.each([
    [{ total: 77, failed: 77 }, "All 77 runs failed."],
    [{ total: 2, failed: 2 }, "Both runs failed."],
    [{ total: 1, failed: 1 }, undefined],
  ])("counts %j as %s", (runs, count) => {
    expect(headline({ problem: { kind: "failed", entry: entry({ status: "error" }) }, runs }).count).toBe(count);
  });

  it("counts a run's refused calls and says why", () => {
    const run = entry({ refused_call_count: 1 }, [rejected, createApiWrite({ outcome: "success" })]);

    const text = headline({ problem: { kind: "refused", call: rejected, entry: run } });

    expect(text).toMatchObject({ tone: "warn", title: "Home Assistant refused 1 of 2 calls at 10:05:33 AM." });
    expect(sentenceText(text.detail)).toBe(
      "water_if_dry called valve.open_valve on Greenhouse valve. Device is offline.",
    );
  });

  it("says a call that got no answer wasn't answered", () => {
    const lost = { ...rejected, outcome: "connection_lost" as const };

    expect(headline({ problem: { kind: "refused", call: lost, entry: null } }).title).toBe(
      "A call was not answered at 10:05:33 AM.",
    );
  });

  it("says a stopped app is stopped before the failure it stopped with, without the alarm", () => {
    const failed = entry({ status: "error", error_type: "KeyError", error_message: "lamp" });
    const text = headline({
      problem: { kind: "failed", entry: failed },
      runs: { total: 9, failed: 3 },
      stopped: "Stopped.",
    });

    expect(text).toMatchObject({ tone: "neutral", title: "Stopped.", count: "3 of 9 runs failed." });
    expect(text.detail[0]).toEqual({ code: "water_if_dry" });
    expect(sentenceText(text.detail)).toBe("water_if_dry failed at 10:05:33 AM. KeyError: lamp.");
  });

  it("does the same for a stopped app's refused call", () => {
    const text = headline({ problem: { kind: "refused", call: rejected, entry: null }, stopped: "Stopped." });

    expect(text).toMatchObject({ tone: "neutral", title: "Stopped." });
    expect(sentenceText(text.detail)).toContain("Home Assistant refused a call at 10:05:33 AM.");
  });

  it("still leads with a stopped app that can't start", () => {
    const text = headline({
      notWorking: { title: "Needs a Hassette restart.", message: null },
      problem: { kind: "failed", entry: entry({ status: "error" }) },
      stopped: "Stopped.",
    });

    expect(text).toMatchObject({ tone: "bad", title: "Needs a Hassette restart." });
  });

  it("says what ran last when nothing went wrong", () => {
    const text = headline({ lastRun: { name: "copy_offsite", ts: TS } });

    expect(text).toMatchObject({ tone: "good", title: "No failures in the last 24 hours." });
    expect(sentenceText(text.detail)).toBe("copy_offsite was the last to run, at 10:05:33 AM.");
  });

  it("leads with a stopped app being stopped when nothing went wrong either", () => {
    const text = headline({ lastRun: { name: "copy_offsite", ts: TS }, stopped: "Stopped." });

    expect(text).toMatchObject({ tone: "neutral", title: "Stopped." });
    expect(sentenceText(text.detail)).toBe(
      "No failures in the last 24 hours. copy_offsite was the last to run, at 10:05:33 AM.",
    );
  });
});

describe("headlineFor with history removed", () => {
  const removedBefore = TS - 3600;

  it("claims no failures only since what's left begins, and not that nothing ran", () => {
    const text = headline({ removedBefore });
    expect(text.title).toMatch(/^No failures since .+\.$/);
    expect(text.detail.join("")).toMatch(/^History before .+ was removed to stay under the size limit\.$/);
  });

  it("still says what ran last", () => {
    const text = headline({ removedBefore, lastRun: { name: "water", ts: TS } });
    expect(text.detail[text.detail.length - 1]).toMatch(/^ History before /);
    expect(text.detail[0]).toEqual({ code: "water" });
  });
});

describe("headlineFor when runs may be missing", () => {
  it("doesn't say that nothing ran", () => {
    const text = headline({ mayBeMissing: true });
    expect(text).toMatchObject({ tone: "warn", title: "No failures found in the last 24 hours." });
    expect(text.detail).toEqual(["No runs found, but some may be missing."]);
  });

  it("still says so when older history was removed too", () => {
    const text = headline({ mayBeMissing: true, removedBefore: TS - 3600 });
    expect(text.title).toMatch(/^No failures found since .+\.$/);
    expect(text.detail.join("")).toMatch(/^No runs found, but some may be missing\. History before /);
  });
});

describe("problemFrom", () => {
  it("prefers a failure to a refused call", () => {
    const failed = entry({ status: "error" });
    const refused = entry({ refused_call_count: 1 }, [rejected]);

    expect(problemFrom([failed], [refused])?.kind).toBe("failed");
    expect(problemFrom([], [refused])).toMatchObject({ kind: "refused", call: rejected });
  });

  it("reports a refused call made outside any run", () => {
    const write: TimelineEntry = {
      type: "write",
      ts: TS,
      app_key: "plants",
      instance_name: "inst_0",
      write: { ...rejected, execution_id: null },
    };

    expect(problemFrom([], [write])).toMatchObject({ kind: "refused", entry: null });
  });
});
