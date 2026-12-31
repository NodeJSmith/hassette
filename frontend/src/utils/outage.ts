/** The times Hassette itself was down, when no handler or job could run. */

import type { DiagnosticsHistory } from "@/api/endpoints";

import { clockTime, dayName, whenInSentence } from "./day-time";

/** A stop shorter than this is an ordinary restart or update. */
export const OUTAGE_MIN_SECONDS = 300;

export interface Outage {
  from: number;
  to: number;
}

/** The latest outage among some restarts, which come newest first. */
export function latestOutage(restarts: DiagnosticsHistory["restarts"]): Outage | null {
  const restart = restarts.find(({ down_seconds }) => (down_seconds ?? 0) >= OUTAGE_MIN_SECONDS);
  return restart ? { from: restart.ts - (restart.down_seconds ?? 0), to: restart.ts } : null;
}

/** "down from 3:28 AM to 1:59 PM", with the days when it wasn't all today. */
export function outageText({ from, to }: Outage, nowMs: number): string {
  const time = (ts: number) => (dayName(from, nowMs) === "Today" ? clockTime(ts) : whenInSentence(ts, nowMs));
  return `down from ${time(from)} to ${time(to)}`;
}
