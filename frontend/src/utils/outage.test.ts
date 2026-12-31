import { describe, expect, it } from "vitest";

import { latestOutage, OUTAGE_MIN_SECONDS, outageText } from "./outage";

const at = (day: number, hour: number, minute = 0) => new Date(2026, 11, day, hour, minute).getTime() / 1000;
const restart = (ts: number, down_seconds: number | null) => ({
  type: "session_start" as const,
  ts,
  session_id: ts,
  down_seconds,
});

describe("latestOutage", () => {
  it("is the newest stop long enough to matter", () => {
    const restarts = [
      restart(400, null),
      restart(300, OUTAGE_MIN_SECONDS - 1),
      restart(200, OUTAGE_MIN_SECONDS),
      restart(100, OUTAGE_MIN_SECONDS * 2),
    ];
    expect(latestOutage(restarts)).toEqual({ from: 200 - OUTAGE_MIN_SECONDS, to: 200 });
  });

  it("is null when every stop was short", () => {
    expect(latestOutage([restart(300, 5)])).toBeNull();
  });
});

describe("outageText", () => {
  const nowMs = at(30, 17) * 1000;

  it("gives only times for one that was all today", () => {
    expect(outageText({ from: at(30, 3, 28), to: at(30, 13, 59) }, nowMs)).toBe("down from 3:28 AM to 1:59 PM");
  });

  it("names the days otherwise", () => {
    expect(outageText({ from: at(29, 22), to: at(30, 7) }, nowMs)).toBe(
      "down from yesterday 10:00 PM to today 7:00 AM",
    );
  });
});
