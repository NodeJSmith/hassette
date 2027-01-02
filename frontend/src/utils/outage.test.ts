import { describe, expect, it } from "vitest";

import type { DiagnosticsHistory } from "@/api/endpoints";
import { createConnectionOutage as lost, createDiagnosticsHistory } from "@/test/factories";

import { latestOutage, OUTAGE_MIN_SECONDS, OUTAGE_SHOWN_SECONDS, outageText } from "./outage";

const at = (day: number, hour: number, minute = 0) => new Date(2026, 11, day, hour, minute).getTime() / 1000;
const restart = (ts: number, down_seconds: number | null) => ({
  type: "session_start" as const,
  ts,
  session_id: ts,
  down_seconds,
});
const latest = (overrides: Partial<DiagnosticsHistory>, now = 5000) =>
  latestOutage(createDiagnosticsHistory(overrides), now * 1000);

describe("latestOutage", () => {
  it("is the newest stop long enough to matter", () => {
    const restarts = [
      restart(4000, null),
      restart(3000, OUTAGE_MIN_SECONDS - 1),
      restart(2000, OUTAGE_MIN_SECONDS),
      restart(1000, OUTAGE_MIN_SECONDS * 2),
    ];
    expect(latest({ restarts })).toEqual({ what: "hassetteDown", from: 2000 - OUTAGE_MIN_SECONDS, to: 2000 });
  });

  it("is null when every stop and lost connection was short", () => {
    const short = OUTAGE_MIN_SECONDS - 1;
    expect(latest({ restarts: [restart(3000, short)], outages: [lost(2000, short)] })).toBeNull();
  });

  it("counts a long loss of Home Assistant the same", () => {
    const outages = [lost(3000, 6), lost(2000, OUTAGE_MIN_SECONDS)];
    expect(latest({ outages })).toMatchObject({
      what: "homeAssistantLost",
      from: 2000 - OUTAGE_MIN_SECONDS,
      to: 2000,
    });
  });

  it("is whichever of the two ended last", () => {
    const restarts = [restart(2000, OUTAGE_MIN_SECONDS)];
    expect(latest({ restarts, outages: [lost(3000, OUTAGE_MIN_SECONDS)] })?.what).toBe("homeAssistantLost");
    expect(latest({ restarts, outages: [lost(1000, OUTAGE_MIN_SECONDS)] })?.what).toBe("hassetteDown");
  });

  it("leaves out a loss that is still going, and one of unknown length", () => {
    const stillDown = lost(3000, OUTAGE_MIN_SECONDS, { ending: "still_down", ended_ts: null });
    const unknown = lost(2000, OUTAGE_MIN_SECONDS, { duration_seconds: null, rows_missing: true });
    expect(latest({ outages: [stillDown, unknown] })).toBeNull();
  });
});

describe("latestOutage a day later", () => {
  const ended = 1_000_000;

  it.each([
    ["restart", { restarts: [restart(ended, OUTAGE_MIN_SECONDS)] }],
    ["lost connection", { outages: [lost(ended, OUTAGE_MIN_SECONDS)] }],
  ])("lets go of a %s that ended 24 hours ago", (_, history) => {
    expect(latest(history, ended + OUTAGE_SHOWN_SECONDS - 1)).not.toBeNull();
    expect(latest(history, ended + OUTAGE_SHOWN_SECONDS)).toBeNull();
  });
});

describe("outageText", () => {
  const nowMs = at(30, 17) * 1000;

  it("gives only times for one that was all today", () => {
    expect(outageText({ what: "hassetteDown", from: at(30, 3, 28), to: at(30, 13, 59) }, nowMs)).toBe(
      "was down from 3:28 AM to 1:59 PM",
    );
  });

  it("doesn't say Home Assistant came back when Hassette stopped first", () => {
    const stopped = (from: number, to: number) =>
      latest({ outages: [lost(to, to - from, { ending: "hassette_stopped" })] })!;
    expect(outageText(stopped(at(30, 1, 10), at(30, 7, 20)), nowMs)).toBe(
      "lost Home Assistant from 1:10 AM until Hassette stopped at 7:20 AM",
    );
    expect(outageText(stopped(at(29, 22), at(30, 7)), nowMs)).toBe(
      "lost Home Assistant from yesterday 10:00 PM until Hassette stopped today 7:00 AM",
    );
  });

  it("names the days otherwise", () => {
    expect(outageText({ what: "homeAssistantLost", from: at(29, 22), to: at(30, 7) }, nowMs)).toBe(
      "lost Home Assistant from yesterday 10:00 PM to today 7:00 AM",
    );
  });
});
