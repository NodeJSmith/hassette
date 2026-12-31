/** What Hassette counted about itself, gathered into the rows and bursts the page shows. */

import type { CounterSlice, CounterTotal } from "@/api/endpoints";
import { findDiagnosticsPartById, type HassettePart } from "@/utils/hassette-parts";

/** A counter saves what it counted per 5 minutes, so slices this close together are one burst. */
const BURST_GAP_SECONDS = 300;

/** One row of Details: the counters that lose the same thing for different reasons, added up. */
export interface CounterRow {
  part: HassettePart;
  name: string;
  meaning: string;
  kind: CounterTotal["kind"];
  count: number;
  reasons: { reason: string; count: number }[];
  /** The stretches it went up in, newest first. */
  bursts: Burst[];
  firstTs: number | null;
  lastTs: number | null;
}

export interface Burst {
  firstTs: number;
  lastTs: number;
  count: number;
}

/** Joins slices that are close in time, newest burst first. */
export function bursts(slices: Burst[]): Burst[] {
  const merged: Burst[] = [];
  for (const slice of [...slices].sort((a, b) => a.firstTs - b.firstTs)) {
    const last = merged[merged.length - 1];
    if (last && slice.firstTs - last.lastTs <= BURST_GAP_SECONDS) {
      last.lastTs = Math.max(last.lastTs, slice.lastTs);
      last.count += slice.count;
    } else {
      merged.push({ ...slice });
    }
  }
  return merged.reverse();
}

function toBurst(slice: CounterSlice): Burst {
  return { firstTs: slice.first_ts, lastTs: slice.last_ts, count: slice.count };
}

export function counterRows(counters: CounterTotal[], slices: CounterSlice[]): CounterRow[] {
  const byRow = new Map<string, CounterTotal[]>();
  for (const counter of counters) {
    const key = `${counter.part}\n${counter.name}`;
    byRow.set(key, [...(byRow.get(key) ?? []), counter]);
  }

  // A server newer than this page can name a part it has no section for, and none of the views shows it.
  return [...byRow.values()].flatMap((group) => {
    const [first] = group;
    const part = findDiagnosticsPartById(first.part)?.name;
    // A server newer than this page can name a part it has no section for, and none of the views shows it.
    if (!part) return [];
    const ids = new Set(group.map((counter) => counter.counter));
    const own = slices.filter((slice) => ids.has(slice.counter)).map(toBurst);
    return {
      part,
      name: first.name,
      meaning: first.meaning,
      kind: first.kind,
      count: group.reduce((sum, counter) => sum + counter.count, 0),
      reasons: group.map((counter) => ({ reason: counter.reason, count: counter.count })),
      bursts: bursts(own),
      firstTs: own.length ? Math.min(...own.map((slice) => slice.firstTs)) : null,
      lastTs: own.length ? Math.max(...own.map((slice) => slice.lastTs)) : null,
    };
  });
}

/** One stretch in which records were lost: what was, under which parts, and from when to when. */
export interface Loss {
  firstTs: number;
  lastTs: number;
  rows: { part: HassettePart; name: string; meaning: string; count: number }[];
}

/** The lost records, as stretches of time across every counter, newest first. */
export function losses(rows: CounterRow[]): Loss[] {
  const each = rows
    .filter((row) => row.kind === "loss")
    .flatMap((row) => row.bursts.map((burst) => ({ row, burst })))
    .sort((a, b) => a.burst.firstTs - b.burst.firstTs);

  const stretches: Loss[] = [];
  for (const { row, burst } of each) {
    let stretch: Loss | undefined = stretches[stretches.length - 1];
    if (!stretch || burst.firstTs - stretch.lastTs > BURST_GAP_SECONDS) {
      stretch = { firstTs: burst.firstTs, lastTs: burst.lastTs, rows: [] };
      stretches.push(stretch);
    }
    stretch.lastTs = Math.max(stretch.lastTs, burst.lastTs);
    const listed = stretch.rows.find((entry) => entry.name === row.name && entry.part === row.part);
    if (listed) listed.count += burst.count;
    else stretch.rows.push({ part: row.part, name: row.name, meaning: row.meaning, count: burst.count });
  }
  return stretches.reverse();
}
