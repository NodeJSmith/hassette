/** What the Logs list asks the server for, and what it works out from the counts. */

import type { LogCountGroup, LogEntry, LogsQuery } from "@/api/endpoints";
import { dayLabel, momentText } from "@/utils/day-time";
import { lastDotSegment, pluralize } from "@/utils/format";

/** The app key the server reads as "lines no app owns"; here it means every line Hassette itself wrote. */
export const HASSETTE_APP = "__hassette__";

export type LevelChoice = "error" | "warning" | "info" | "debug";
export type LogSort = "newest" | "oldest" | "level" | "app" | "handler";
type ApiLevel = LogEntry["level"];

export const LEVEL_CHOICES: Record<LevelChoice, { text: string; levels: readonly ApiLevel[] }> = {
  error: { text: "Error", levels: ["ERROR", "CRITICAL"] },
  warning: { text: "Warning", levels: ["WARNING"] },
  info: { text: "Info", levels: ["INFO"] },
  debug: { text: "Debug", levels: ["DEBUG"] },
};

export const LEVEL_KEYS = Object.keys(LEVEL_CHOICES) as LevelChoice[];

export interface LogFilters {
  /** An app key, `HASSETTE_APP`, or "" for every app. */
  app: string;
  /** A handler or job by method name alone, or "" for all. */
  handler: string;
  levels: readonly LevelChoice[];
  search: string;
}

/** The app whose lines a list is limited to from outside its filters: an app's Logs tab. */
export interface LogScope {
  appKey?: string;
  instanceName?: string;
  /** Around a moment every line is listed: it's a short stretch, and Hassette's own lines may explain it. */
  everything?: boolean;
}

/** Whether something was asked for, which lists Hassette's info lines and debug lines too. */
export function isAsked(filters: LogFilters, scope: LogScope): boolean {
  return Boolean(
    scope.everything || filters.levels.length || filters.search || filters.handler || filters.app === HASSETTE_APP,
  );
}

function levelsOf(choices: readonly LevelChoice[]): ApiLevel[] {
  return choices.flatMap((choice) => LEVEL_CHOICES[choice].levels);
}

const LISTED_BY_DEFAULT: readonly ApiLevel[] = ["INFO", "WARNING", "ERROR", "CRITICAL"];

/** Whether the server would list a group's lines under these filters. The search is already applied to the groups. */
export function isListed(group: LogCountGroup, filters: LogFilters, scope: LogScope): boolean {
  if (filters.app === HASSETTE_APP) {
    if (group.author !== "framework") return false;
  } else if (filters.app && group.app_key !== filters.app) {
    return false;
  }
  if (filters.handler && (!group.handler_method || lastDotSegment(group.handler_method) !== filters.handler)) {
    return false;
  }
  const picked = levelsOf(filters.levels);
  if (picked.length && !picked.includes(group.level)) return false;
  if (isAsked(filters, scope)) return true;
  // The default view: no debug lines, and from Hassette only what's wrong.
  if (!LISTED_BY_DEFAULT.includes(group.level)) return false;
  return group.author === "app" || group.level !== "INFO";
}

export function sumCounts(groups: readonly LogCountGroup[]): number {
  return groups.reduce((total, group) => total + group.count, 0);
}

export function countListed(groups: readonly LogCountGroup[], filters: LogFilters, scope: LogScope): number {
  return sumCounts(groups.filter((group) => isListed(group, filters, scope)));
}

/** The query for one page of the list. `handlerMethods` are the full names behind `filters.handler`. */
export function logsQuery(
  filters: LogFilters,
  sort: LogSort,
  scope: LogScope,
  handlerMethods: readonly string[],
): LogsQuery {
  const asked = isAsked(filters, scope);
  const picked = levelsOf(filters.levels);
  const byHassette = filters.app === HASSETTE_APP;
  return {
    sort,
    app_key: scope.appKey ?? (byHassette ? undefined : filters.app || undefined),
    instance_name: scope.instanceName,
    level: picked.length ? picked : asked ? undefined : [...LISTED_BY_DEFAULT],
    handler: filters.handler ? [...handlerMethods] : undefined,
    search: filters.search || undefined,
    author: byHassette ? "framework" : asked ? "all" : undefined,
  };
}

/** The full method names that go by a short name, among the groups. A handler and a job can share one. */
export function handlerMethodsFor(groups: readonly LogCountGroup[], name: string): string[] {
  const methods = groups.flatMap((group) =>
    group.handler_method && lastDotSegment(group.handler_method) === name ? [group.handler_method] : [],
  );
  return [...new Set(methods)].sort();
}

export interface LogHeadline {
  tone: "good" | "warn" | "bad";
  title: string;
  /** Who logged the latest line and when. `fromIsCode` says `from` is a handler's name, not an app's. */
  latest: { lead: string; from: string | null; fromIsCode: boolean; when: string } | null;
  /** The sentence after it. */
  also: string;
  /** What the headline's link filters the list to. */
  show: "error" | "warning" | null;
}

/**
 * The worst thing logged in the range. `appName` names an app; leave it out on an app's own tab, where the line's
 * handler names it instead.
 */
export function logHeadline(
  groups: readonly LogCountGroup[],
  range: string,
  nowMs: number,
  appName?: (appKey: string | null) => string,
): LogHeadline {
  const of = (choice: LevelChoice) => groups.filter((group) => LEVEL_CHOICES[choice].levels.includes(group.level));
  const errors = of("error");
  const warnings = of("warning");
  const worst = errors.length ? errors : warnings;
  const count = sumCounts(worst);
  const warningCount = sumCounts(warnings);

  if (count === 0) {
    return { tone: "good", title: `No errors ${range}.`, latest: null, also: "No warnings either.", show: null };
  }

  const latest = worst.reduce((a, b) => (b.latest_timestamp > a.latest_timestamp ? b : a));
  const handler = latest.handler_method ? lastDotSegment(latest.handler_method) : null;
  return {
    tone: errors.length ? "bad" : "warn",
    title: `${pluralize(count, errors.length ? "error" : "warning")} ${range}.`,
    latest: {
      lead: count > 1 ? "The latest was" : "",
      from: appName ? appName(latest.app_key) : handler,
      fromIsCode: !appName,
      when: momentText(latest.latest_timestamp, nowMs),
    },
    also: !errors.length
      ? "There were no errors."
      : warningCount
        ? `There ${warningCount === 1 ? "was" : "were"} also ${pluralize(warningCount, "warning")}.`
        : "",
    show: errors.length ? "error" : "warning",
  };
}

export interface LogSection {
  heading: string;
  entries: LogEntry[];
}

const LEVEL_HEADINGS: Record<ApiLevel, string> = {
  CRITICAL: "Critical",
  ERROR: "Error",
  WARNING: "Warning",
  INFO: "Info",
  DEBUG: "Debug",
};

/** Splits the sorted lines under their headings, keeping the server's order. */
export function logSections(
  entries: readonly LogEntry[],
  sort: LogSort,
  nowMs: number,
  appName: (appKey: string | null) => string,
): LogSection[] {
  const headingOf: Record<LogSort, (entry: LogEntry) => string> = {
    newest: (entry) => dayLabel(entry.timestamp, nowMs),
    oldest: (entry) => dayLabel(entry.timestamp, nowMs),
    level: (entry) => LEVEL_HEADINGS[entry.level],
    app: (entry) => appName(entry.app_key ?? null),
    handler: (entry) => (entry.handler ? lastDotSegment(entry.handler.handler_method) : "Outside a handler"),
  };
  const sections: LogSection[] = [];
  for (const entry of entries) {
    const heading = headingOf[sort](entry);
    const last = sections[sections.length - 1];
    if (last?.heading === heading) last.entries.push(entry);
    else sections.push({ heading, entries: [entry] });
  }
  return sections;
}

/** What a function named on a line is, since its name alone doesn't say. */
export function functionRole(entry: LogEntry): { role: string; name: string } | null {
  if (entry.handler) {
    return {
      role: entry.handler.kind === "job" ? "Scheduled job" : "Handler",
      name: lastDotSegment(entry.handler.handler_method),
    };
  }
  if (!entry.func_name) return null;
  return { role: entry.func_name === "on_initialize" ? "Startup hook" : "Function", name: entry.func_name };
}

/** A line as text, for the clipboard. */
export function lineText(entry: LogEntry, appName: string): string {
  const head = `${new Date(entry.timestamp * 1000).toISOString()} ${entry.level} ${appName}: ${entry.message}`;
  return entry.exc_info ? `${head}\n${entry.exc_info}` : head;
}
