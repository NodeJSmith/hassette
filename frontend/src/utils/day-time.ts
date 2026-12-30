/** Times as the redesigned pages show them: 12-hour, with the day as "Today", "Yesterday" or a date. */

import { MS_PER_SECOND } from "./format";

export type DayName = "Today" | "Yesterday" | "Earlier";

/** "4:15 PM" */
export function clockTime(ts: number): string {
  return new Date(ts * MS_PER_SECOND).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", hour12: true });
}

/** "Dec 24" */
function monthAndDay(ts: number): string {
  return new Date(ts * MS_PER_SECOND).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** Which day group a time falls in, counting calendar days in the browser's time zone. */
export function dayName(ts: number, nowMs: number): DayName {
  const then = new Date(ts * MS_PER_SECOND).toDateString();
  const now = new Date(nowMs);
  if (then === now.toDateString()) return "Today";
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  return then === yesterday.toDateString() ? "Yesterday" : "Earlier";
}

/** The time with its day, for a list that isn't split by day: "Today 4:14 PM", "Dec 24 5:10 PM". */
export function dayAndTime(ts: number, nowMs: number): string {
  const day = dayName(ts, nowMs);
  const label = day === "Earlier" ? monthAndDay(ts) : day;
  return `${label} ${clockTime(ts)}`;
}

/** The time as it reads inside a sentence: "today at 3:12 AM", "yesterday at 9:00 PM", "on Dec 24 at 5:10 PM". */
export function momentText(ts: number, nowMs: number): string {
  const day = dayName(ts, nowMs);
  return `${day === "Earlier" ? `on ${monthAndDay(ts)}` : day.toLowerCase()} at ${clockTime(ts)}`;
}
