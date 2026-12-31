import { describe, expect, it } from "vitest";

import type { DiagnosticsHistory } from "@/api/endpoints";
import { createDiagnosticsHistory } from "@/test/factories";

import { latestOutage, OUTAGE_MIN_SECONDS, outageText } from "./outage";

const at = (day: number, hour: number, minute = 0) => new Date(2026, 11, day, hour, minute).getTime() / 1000;
const restart = (ts: number, down_seconds: number | null) => ({
  type: "session_start" as const,
  ts,
  session_id: ts,
  down_seconds,
});
type Lost = DiagnosticsHistory["outages"][number];
const lost = (ended_ts: number, duration_seconds: number, overrides: Partial<Lost> = {}): Lost => ({
  started_ts: ended_ts - duration_seconds,
  ended_ts,
  duration_seconds,
  ending: "reconnected",
  rows_missing: false,
  ...overrides,
});
const latest = (overrides: Partial<DiagnosticsHistory>) => latestOutage(createDiagnosticsHistory(overrides));

describe("latestOutage", () => {
  it("is the newest stop long enough to matter", () => {
    const restarts = [
      restart(4000, null),
      restart(3000, OUTAGE_MIN_SECONDS - 1),
      restart(2000, OUTAGE_MIN_SECONDS),
      restart(1000, OUTAGE_MIN_SECONDS * 2),
    ];
    expect(latest({ restarts })).toEqual({ what: "hassette", from: 2000 - OUTAGE_MIN_SECONDS, to: 2000 });
  });

  it("is null when every stop and lost connection was short", () => {
    const short = OUTAGE_MIN_SECONDS - 1;
    expect(latest({ restarts: [restart(3000, short)], outages: [lost(2000, short)] })).toBeNull();
  });

  it("counts a long loss of Home Assistant the same", () => {
    const outages = [lost(3000, 6), lost(2000, OUTAGE_MIN_SECONDS)];
    expect(latest({ outages })).toEqual({ what: "homeAssistant", from: 2000 - OUTAGE_MIN_SECONDS, to: 2000 });
  });

  it("is whichever of the two ended last", () => {
    const restarts = [restart(2000, OUTAGE_MIN_SECONDS)];
    expect(latest({ restarts, outages: [lost(3000, OUTAGE_MIN_SECONDS)] })?.what).toBe("homeAssistant");
    expect(latest({ restarts, outages: [lost(1000, OUTAGE_MIN_SECONDS)] })?.what).toBe("hassette");
  });

  it("leaves out a loss that is still going, and one of unknown length", () => {
    const stillDown = lost(3000, OUTAGE_MIN_SECONDS, { ending: "still_down", ended_ts: null });
    const unknown = lost(2000, OUTAGE_MIN_SECONDS, { duration_seconds: null, rows_missing: true });
    expect(latest({ outages: [stillDown, unknown] })).toBeNull();
  });
});

describe("outageText", () => {
  const nowMs = at(30, 17) * 1000;

  it("gives only times for one that was all today", () => {
    expect(outageText({ what: "hassette", from: at(30, 3, 28), to: at(30, 13, 59) }, nowMs)).toBe(
      "was down from 3:28 AM to 1:59 PM",
    );
  });

  it("names the days otherwise", () => {
    expect(outageText({ what: "homeAssistant", from: at(29, 22), to: at(30, 7) }, nowMs)).toBe(
      "lost Home Assistant from yesterday 10:00 PM to today 7:00 AM",
    );
  });
});
