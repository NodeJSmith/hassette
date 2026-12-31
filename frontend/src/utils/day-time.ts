/** Times as the pages show them: 12-hour, with the day as "Today", "Yesterday" or a date. */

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

/** "4:15:09 PM", for lines that can be a second apart. */
export function clockTimeSeconds(ts: number): string {
  return new Date(ts * MS_PER_SECOND).toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
  });
}

/** "Today", "Yesterday" or "Dec 24". */
export function dayLabel(ts: number, nowMs: number): string {
  const day = dayName(ts, nowMs);
  return day === "Earlier" ? monthAndDay(ts) : day;
}

/** The time with its day, for a list that isn't split by day: "Today 4:14 PM", "Dec 24 5:10 PM". */
export function dayAndTime(ts: number, nowMs: number): string {
  return `${dayLabel(ts, nowMs)} ${clockTime(ts)}`;
}

/** The time in a column of times: "4:14 PM" today, else with its day. */
export function listTime(ts: number, nowMs: number): string {
  return dayName(ts, nowMs) === "Today" ? clockTime(ts) : dayAndTime(ts, nowMs);
}

/** The time as it reads inside a sentence: "today at 3:12 AM", "yesterday at 9:00 PM", "on Dec 24 at 5:10 PM". */
export function momentText(ts: number, nowMs: number, time: string = clockTime(ts)): string {
  return `${dayName(ts, nowMs) === "Earlier" ? "on " : ""}${dayAtTime(ts, nowMs, time)}`;
}

/** When something happens, inside a sentence: "today 4:14 PM", "tomorrow 2:15 AM", "Dec 24 5:10 PM". */
export function whenInSentence(ts: number, nowMs: number): string {
  const tomorrow = new Date(nowMs);
  tomorrow.setDate(tomorrow.getDate() + 1);
  if (new Date(ts * MS_PER_SECOND).toDateString() === tomorrow.toDateString()) return `tomorrow ${clockTime(ts)}`;
  return dayAndTime(ts, nowMs).replace(/^(Today|Yesterday)/, (day) => day.toLowerCase());
}

/** A job's next run: "at 4:20 PM" today, else with its day. */
export function nextRunAt(ts: number, nowMs: number): string {
  return dayName(ts, nowMs) === "Today" ? `at ${clockTime(ts)}` : whenInSentence(ts, nowMs);
}

/** A day with a time of it: "today at 3:12 AM", "yesterday at 9:00 PM", "Dec 24 at 5:10 PM". */
export function dayAtTime(ts: number, nowMs: number, time: string): string {
  return `${dayLabel(ts, nowMs).replace(/^(Today|Yesterday)$/, (day) => day.toLowerCase())} at ${time}`;
}

/** "at 3:22:09 PM" today, else "yesterday at 3:22:09 PM" or "on Dec 24 at 3:22:09 PM". */
export function whenWords(ts: number, nowMs: number): string {
  const time = clockTimeSeconds(ts);
  return dayName(ts, nowMs) === "Today" ? `at ${time}` : momentText(ts, nowMs, time);
}
