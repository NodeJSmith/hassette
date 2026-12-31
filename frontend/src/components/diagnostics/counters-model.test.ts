import { describe, expect, it } from "vitest";

import type { CounterSlice, CounterTotal } from "@/api/endpoints";

import { bursts, counterRows, losses } from "./counters-model";

const total = (counter: string, name: string, count: number, overrides: Partial<CounterTotal> = {}): CounterTotal => ({
  counter,
  part: "history",
  name,
  meaning: `${name} meaning`,
  reason: `${counter} reason`,
  kind: "loss",
  count,
  ...overrides,
});

const slice = (counter: string, firstTs: number, lastTs: number, count: number): CounterSlice => ({
  counter,
  session_id: 1,
  slice_start: firstTs - (firstTs % 300),
  count,
  first_ts: firstTs,
  last_ts: lastTs,
});

describe("counters", () => {
  it("joins slices less than five minutes apart, newest burst first", () => {
    const merged = bursts([
      { firstTs: 2000, lastTs: 2010, count: 1 },
      { firstTs: 100, lastTs: 290, count: 2 },
      { firstTs: 310, lastTs: 320, count: 3 },
    ]);

    expect(merged).toEqual([
      { firstTs: 2000, lastTs: 2010, count: 1 },
      { firstTs: 100, lastTs: 320, count: 5 },
    ]);
  });

  it("gives counters that lose the same thing one row, with a line per reason", () => {
    const [row, ...others] = counterRows(
      [total("overflow", "Runs not saved", 2), total("exhausted", "Runs not saved", 3)],
      [slice("overflow", 100, 110, 2), slice("exhausted", 5000, 5001, 3)],
    );

    expect(others).toEqual([]);
    expect(row.count).toBe(5);
    expect(row.reasons).toEqual([
      { reason: "overflow reason", count: 2 },
      { reason: "exhausted reason", count: 3 },
    ]);
    expect([row.firstTs, row.lastTs, row.bursts.length]).toEqual([100, 5001, 2]);
  });

  it("groups what was lost at the same time, leaving out what only failed", () => {
    const rows = counterRows(
      [
        total("runs", "Runs not saved", 12),
        total("lines", "Log lines not saved", 40, { part: "logs" }),
        total("errors", "Error handlers that failed", 1, { kind: "failure" }),
      ],
      [slice("runs", 100, 200, 12), slice("lines", 110, 260, 40), slice("errors", 120, 120, 1)],
    );

    const [stretch, ...others] = losses(rows);

    expect(others).toEqual([]);
    expect([stretch.firstTs, stretch.lastTs]).toEqual([100, 260]);
    expect(stretch.rows.map((row) => [row.name, row.count])).toEqual([
      ["Runs not saved", 12],
      ["Log lines not saved", 40],
    ]);
  });
});
