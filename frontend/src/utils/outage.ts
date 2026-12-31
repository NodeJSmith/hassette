/** The times apps missed what happened: Hassette itself was down, or it had lost Home Assistant. */

import type { DiagnosticsHistory } from "@/api/endpoints";

import { clockTime, dayName, whenInSentence } from "./day-time";
import { MS_PER_SECOND } from "./format";

/** A stop shorter than this is an ordinary restart or update, and a lost connection this short a brief drop. */
export const OUTAGE_MIN_SECONDS = 300;

/** How long after it ended an outage is still pointed out. Later it's only in Diagnostics' Activity. */
export const OUTAGE_SHOWN_SECONDS = 24 * 60 * 60;

/**
 * How often to ask again while the history says Home Assistant is still gone. The message that it's back can come
 * before that is written, so the refresh it causes can miss it.
 */
export const STILL_LOST_REFETCH_MS = 30_000;

/** What apps missed, for a sentence to finish: "Handlers and jobs didn’t run during that time." */
export const MISSED = {
  hassetteDown: "Handlers and jobs didn’t run",
  homeAssistantLost: "Handlers didn’t see what changed in Home Assistant",
};

export interface Outage {
  what: keyof typeof MISSED;
  from: number;
  /** When it ended. For "homeAssistantLost" with `untilStopped`, that's when Hassette stopped, with it still gone. */
  to: number;
  untilStopped?: boolean;
}

/**
 * The latest outage of either kind, if it ended in the last day. One that is still going isn't here: every page already
 * says so.
 */
export function latestOutage({ restarts, outages: lostConnections }: DiagnosticsHistory, nowMs: number): Outage | null {
  const long = (seconds: number | null | undefined): seconds is number => (seconds ?? 0) >= OUTAGE_MIN_SECONDS;
  const found: Outage[] = [
    ...restarts.flatMap(({ ts, down_seconds }) =>
      long(down_seconds) ? [{ what: "hassetteDown" as const, from: ts - down_seconds, to: ts }] : [],
    ),
    ...lostConnections.flatMap(({ started_ts, ended_ts, duration_seconds, ending }) =>
      long(duration_seconds) && typeof ended_ts === "number"
        ? [
            {
              what: "homeAssistantLost" as const,
              from: started_ts,
              to: ended_ts,
              untilStopped: ending === "hassette_stopped",
            },
          ]
        : [],
    ),
  ];
  const latest = found.sort((a, b) => b.to - a.to)[0];
  return latest && nowMs / MS_PER_SECOND - latest.to < OUTAGE_SHOWN_SECONDS ? latest : null;
}

/**
 * What happened to Hassette, for after its name: "was down from 3:28 AM to 1:59 PM", with the days when it wasn't all
 * today.
 */
export function outageText({ what, from, to, untilStopped }: Outage, nowMs: number): string {
  const today = dayName(from, nowMs) === "Today";
  const time = (ts: number) => (today ? clockTime(ts) : whenInSentence(ts, nowMs));
  const happened = what === "hassetteDown" ? "was down" : "lost Home Assistant";
  const end = untilStopped ? `until Hassette stopped ${today ? "at " : ""}${time(to)}` : `to ${time(to)}`;
  return `${happened} from ${time(from)} ${end}`;
}
