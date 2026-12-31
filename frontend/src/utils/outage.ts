/** The times apps missed what happened: Hassette itself was down, or it had lost Home Assistant. */

import type { DiagnosticsHistory } from "@/api/endpoints";

import { clockTime, dayName, whenInSentence } from "./day-time";

/** A stop or a lost connection shorter than this is an ordinary restart or update. */
export const OUTAGE_MIN_SECONDS = 300;

const OUTAGE_WORDS = {
  hassette: { happened: "was down", missed: "Handlers and jobs didn’t run" },
  homeAssistant: { happened: "lost Home Assistant", missed: "Handlers didn’t see what changed in Home Assistant" },
};

export interface Outage {
  what: keyof typeof OUTAGE_WORDS;
  from: number;
  to: number;
}

/** The outage that ended last. One that is still going isn't here: every page already says it can't reach Home Assistant. */
export function latestOutage({ restarts, outages }: DiagnosticsHistory): Outage | null {
  const ended: Outage[] = [
    ...restarts.map(({ ts, down_seconds }) => ({ what: "hassette" as const, from: ts - (down_seconds ?? 0), to: ts })),
    // One with rows missing has no known length, so there's no telling whether it was long.
    ...outages.flatMap(({ started_ts, ended_ts, rows_missing }) =>
      typeof ended_ts === "number" && !rows_missing
        ? [{ what: "homeAssistant" as const, from: started_ts, to: ended_ts }]
        : [],
    ),
  ];
  const [latest] = ended.filter(({ from, to }) => to - from >= OUTAGE_MIN_SECONDS).sort((a, b) => b.to - a.to);
  return latest ?? null;
}

/** What apps missed during one, to end with "." or "during that time." */
export function missedText({ what }: Outage): string {
  return OUTAGE_WORDS[what].missed;
}

/** "was down from 3:28 AM to 1:59 PM", with the days when it wasn't all today. */
export function outageText({ what, from, to }: Outage, nowMs: number): string {
  const time = (ts: number) => (dayName(from, nowMs) === "Today" ? clockTime(ts) : whenInSentence(ts, nowMs));
  return `${OUTAGE_WORDS[what].happened} from ${time(from)} to ${time(to)}`;
}
