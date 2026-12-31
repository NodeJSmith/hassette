/** How the Diagnostics page says lengths of time and counts. */

import { pluralize } from "@/utils/format";

const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** "6 seconds", "3 minutes", "2 hours 5 minutes", "1 day 4 hours". */
export function lengthText(seconds: number): string {
  if (seconds < 1) return "less than a second";
  // Each step rounds to the unit it shows, and moves up if that fills the next one.
  const whole = Math.round(seconds);
  if (whole < MINUTE) return pluralize(whole, "second");
  const minutes = Math.round(seconds / MINUTE);
  if (minutes < MINUTE) return pluralize(minutes, "minute");
  if (minutes < DAY / MINUTE) return twoUnits(minutes, MINUTE, "hour", "minute");
  return twoUnits(Math.round(seconds / HOUR), DAY / HOUR, "day", "hour");
}

/**
 * How long something lasted that is also given by its clock times, in the minutes between those: 1:45 to 1:50 is
 * "5 minutes", though the seconds the clock times leave out may round to 6.
 */
export function spanText(from: number, to: number): string {
  if (to - from < MINUTE) return lengthText(to - from);
  return lengthText((Math.floor(to / MINUTE) - Math.floor(from / MINUTE)) * MINUTE);
}

/** "2 hours 5 minutes": so many of the smaller unit, said in both. */
function twoUnits(count: number, perBig: number, big: string, small: string): string {
  const head = pluralize(Math.floor(count / perBig), big);
  return count % perBig ? `${head} ${pluralize(count % perBig, small)}` : head;
}

/** How long a freeze lasted: "0.5 seconds", "1.4 seconds". */
export function freezeText(seconds: number): string {
  return `${seconds.toFixed(1)} seconds`;
}

/** "once", "twice", "3 times". */
export function timesText(count: number): string {
  if (count === 1) return "once";
  return count === 2 ? "twice" : `${count} times`;
}

/** A counter's name with its count: "12 runs not saved", or "Runs not saved: 1". */
export function countedText(name: string, count: number): string {
  if (count === 1) return `${name}: 1`;
  return `${count.toLocaleString("en-US")} ${name.charAt(0).toLowerCase()}${name.slice(1)}`;
}
