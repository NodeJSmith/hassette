/** Turns timeline entries into App Detail's Activity rows: which ones get a row, and which share one. */

import type { AppRun, TimelineEntry } from "@/api/endpoints";
import { isLeftOut, LEFT_OUT } from "@/utils/app-data";
import { dayLabel } from "@/utils/day-time";
import { type EntityName, isFailedRun, sentenceText, triggerSentence } from "@/utils/run-description";
import { DOWN_STATUSES } from "@/utils/status";

export type RunEntry = Extract<TimelineEntry, { type: "run" }>;
export type MissEntry = Extract<TimelineEntry, { type: "near_miss" }>;

export type ActivityRow =
  /** One run, or quick repeats of the same one, newest first. A folded failure is the latest run, with `repeats`. */
  | { kind: "run"; key: string; ts: number; runs: RunEntry[] }
  | { kind: "miss"; key: string; ts: number; entry: MissEntry }
  /** Something that happened to the app or to Hassette, which has nothing to open. */
  | { kind: "note"; key: string; ts: number; text: string; detail?: string; instance?: string };

/** Runs of the same handler, for the same reason, with the same result, this close together share a row. */
const REPEAT_SECONDS = 10;
/** Status changes this close to a restart are part of it, and the restart's own row says it. */
const RESTART_SECONDS = 120;

export function runKey(run: AppRun): string {
  const { execution } = run;
  return execution.execution_id ?? `${execution.listener_id}-${execution.job_id}-${execution.execution_start_ts}`;
}

/** Whether two runs failed the same way, as the server's `fold_failures` decides it. */
function sameFailure(a: RunEntry, b: RunEntry): boolean {
  return isFailedRun(a.run) && failureKey(a) === failureKey(b);
}

function failureKey({ instance_name: instance, run: { handler, execution } }: RunEntry): string {
  const { status, error_type: type, error_message: message } = execution;
  return JSON.stringify(["failure", instance, handler.kind, handler.handler_method, status, type, message]);
}

function sameRun(a: RunEntry, b: RunEntry, name: EntityName): boolean {
  return (
    a.instance_name === b.instance_name &&
    a.run.handler.handler_method === b.run.handler.handler_method &&
    a.run.execution.status === b.run.execution.status &&
    a.run.execution.error_type === b.run.execution.error_type &&
    a.run.execution.error_message === b.run.execution.error_message &&
    a.run.execution.error_traceback === b.run.execution.error_traceback &&
    a.run.calls.length === b.run.calls.length &&
    sentenceText(triggerSentence(a.run, name)) === sentenceText(triggerSentence(b.run, name))
  );
}

function downFor(seconds: number): string {
  const rounded = Math.max(1, Math.round(seconds));
  if (rounded < 120) return `${rounded} ${rounded === 1 ? "second" : "seconds"}`;
  if (rounded < 7200) return `${Math.round(rounded / 60)} minutes`;
  return `${Math.round(rounded / 3600)} hours`;
}

type FrameworkEntry = Exclude<TimelineEntry, { type: "run" | "near_miss" | "write" }>;
type Note = Extract<ActivityRow, { kind: "note" }>;

const LOST_STATES: ReadonlySet<string> = new Set(["disconnected", "auth_failed"]);

/** The row for an app, connection or restart entry, or `null` when it says nothing a reader can use. */
function noteFor(entry: FrameworkEntry, restarts: readonly number[]): Omit<Note, "kind" | "key" | "ts"> | null {
  const restarting = restarts.some((ts) => Math.abs(ts - entry.ts) <= RESTART_SECONDS);
  switch (entry.type) {
    case "session_start": {
      if (entry.previous_stopped_at === null || entry.previous_stopped_at === undefined) return null;
      const down = entry.down_seconds;
      const crashed = entry.previous_end === "unclean" || entry.previous_end === "fatal";
      const parts = [
        down === null || down === undefined ? null : `Down for ${downFor(down)}`,
        crashed ? "Didn't shut down cleanly" : null,
      ].filter((part) => part !== null);
      return { text: "Hassette restarted", detail: parts.join(". ") || undefined };
    }
    // A framework service failing is Diagnostics' news, and App Detail doesn't ask for it.
    case "session_end":
    case "service":
      return null;
    case "app": {
      const instance = entry.instance_name;
      if (DOWN_STATUSES.has(entry.to_status)) {
        const why = entry.exception_type ?? entry.needs_restart_reason ?? undefined;
        return { text: "The app failed", detail: why, instance };
      }
      if (restarting) return null;
      if (entry.to_status === "running") return { text: "The app started", instance };
      if (entry.to_status === "stopped") return { text: "The app stopped", instance };
      return null;
    }
    case "connection":
      if (LOST_STATES.has(entry.to_status)) {
        // A failed reconnect attempt repeats "disconnected"; only losing a connection is news.
        if (entry.from_status !== "connected") return null;
        return { text: "Lost the connection to Home Assistant", detail: entry.cause ?? undefined };
      }
      if (entry.to_status === "connected" && !restarting) return { text: "Reconnected to Home Assistant" };
      return null;
    case "block":
      if (entry.to_status === "blocked") {
        const why = isLeftOut(entry.reason) ? sentenceText(LEFT_OUT) : entry.reason;
        return { text: "The app was blocked", detail: why ?? undefined };
      }
      if (entry.to_status === "unblocked") return { text: "The app was unblocked" };
      return null;
  }
}

/** @param entries Newest first, as the timeline serves them. */
export function activityRows(entries: readonly TimelineEntry[], name: EntityName): ActivityRow[] {
  // Only restarts that get a row of their own can stand for the status changes around them.
  const restarts = entries
    .filter((e) => e.type === "session_start" && typeof e.previous_stopped_at === "number")
    .map((e) => e.ts);
  const rows: ActivityRow[] = [];
  for (const entry of entries) {
    if (entry.type === "write") continue;
    if (entry.type === "run") {
      const last = rows[rows.length - 1];
      if (
        last?.kind === "run" &&
        // A run listed beside the folded row that stands for it is there because a link named it, or for a refused call.
        !last.runs[0].repeats &&
        !entry.repeats &&
        last.ts - entry.ts <= REPEAT_SECONDS &&
        sameRun(last.runs[0], entry, name)
      ) {
        last.runs.push(entry);
        // Keyed by its oldest run, so the row stays open when another repeat arrives.
        last.key = runKey(entry.run);
        continue;
      }
      // A folded failure's latest run changes each time it fails again, so what it failed with names the row.
      const key = entry.repeats ? failureKey(entry) : runKey(entry.run);
      rows.push({ kind: "run", key, ts: entry.ts, runs: [entry] });
      continue;
    }
    if (entry.type === "near_miss") {
      const { handler, miss, instance_name: instance } = entry;
      const key = `miss-${instance}-${handler.kind}-${handler.id}-${miss.hour_ts}-${miss.filter}`;
      rows.push({ kind: "miss", key, ts: entry.ts, entry });
      continue;
    }
    const note = noteFor(entry, restarts);
    if (note) rows.push({ kind: "note", key: `${entry.type}-${entry.ts}-${rows.length}`, ts: entry.ts, ...note });
  }
  return rows;
}

/** The run Activity opens by itself: the one a link named, else the one the headline is about. */
export interface PinnedRun {
  entry: RunEntry;
  /** A link named it, so it gets its own row even when a folded one stands for it. */
  byLink: boolean;
}

/**
 * Finds the pinned run among the listed entries. When it isn't there, `addMissing` lists it too, in its place by time.
 *
 * @returns The entries, and the id of the run whose row starts open: the pinned one, or the folded one that stands for it.
 */
export function withPinned(
  entries: readonly TimelineEntry[],
  pinned: PinnedRun | null,
  addMissing: boolean,
): { entries: readonly TimelineEntry[]; openId: string | null } {
  if (!pinned) return { entries, openId: null };
  const { entry: run, byLink } = pinned;
  const standsForIt = (entry: TimelineEntry): entry is RunEntry =>
    entry.type === "run" && (runKey(entry.run) === runKey(run.run) || (!byLink && sameFailure(entry, run)));
  const found = entries.find(standsForIt);
  if (found) return { entries, openId: found.run.execution.execution_id ?? null };
  if (!addMissing) return { entries, openId: null };
  const older = entries.findIndex((entry) => entry.ts < run.ts);
  const at = older === -1 ? entries.length : older;
  return {
    entries: [...entries.slice(0, at), run, ...entries.slice(at)],
    openId: run.run.execution.execution_id ?? null,
  };
}

export function rowsByDay(rows: readonly ActivityRow[], nowMs: number): [string, ActivityRow[]][] {
  const days = new Map<string, ActivityRow[]>();
  for (const row of rows) {
    const day = dayLabel(row.ts, nowMs);
    days.set(day, [...(days.get(day) ?? []), row]);
  }
  return [...days];
}

/** An open row. Later lists can group its runs differently, so it's remembered by more than its key. */
export interface Opened {
  key: string;
  /** For a run row: the run it opened on, and what that failed with. */
  run: string | null;
  failure: string | null;
  /** Which of its runs is shown. `null` follows the latest. */
  shown: ShownRun | null;
}

/** Where someone is among the runs an open row stands for. */
export interface Position {
  entry: RunEntry;
  /** Counted from the oldest as 1. `null` when only the run is known, as for one opened from a search. */
  nth: number | null;
  count: number;
}

/** The run an open row stays on while newer ones arrive. */
export interface ShownRun {
  /** The `runKey` of one of the row's runs, which `nth` is counted among. */
  from: string;
  nth: number | null;
  /** Where the time range started when `nth` was counted. */
  since: number | null;
  /** The run itself, when `from` names it. Otherwise the `nth` has to be loaded. */
  entry?: RunEntry;
  /** What was shown before this was asked for, to show until it loads. */
  before?: Position;
}

interface OpenedRowOptions {
  /** Where the time range starts now. */
  since: number | null;
  /** The list gives each failure one row with its repeats, so one without any happened once. */
  folded: boolean;
  /** The run to open on. Defaults to the latest. */
  runId?: string | null;
}

export function openedRow(row: ActivityRow, { since, folded, runId }: OpenedRowOptions): Opened {
  if (row.kind !== "run") return { key: row.key, run: null, failure: null, shown: null };
  const entry = row.runs.find(({ run }) => runKey(run) === runId) ?? row.runs[0];
  const key = runKey(entry.run);
  return {
    key: row.key,
    run: key,
    failure: isFailedRun(entry.run) ? failureKey(entry) : null,
    shown: { from: key, nth: entry.repeats?.count ?? (folded ? 1 : null), since, entry },
  };
}

/**
 * The key of the row that now shows what was opened: the folded row, if that's what it was, else the one its run
 * is in, else the folded row that stands for its failure. A group of quick repeats can keep its key and lose the run.
 */
export function findOpened(rows: readonly ActivityRow[], { key, run, failure }: Opened): string | null {
  const runRows = rows.filter((row) => row.kind === "run");
  const row =
    (key === failure ? rows.find((candidate) => candidate.key === key) : undefined) ??
    runRows.find(({ runs }) => runs.some((entry) => runKey(entry.run) === run)) ??
    rows.find((candidate) => candidate.key === key) ??
    runRows.find(({ runs: [latest] }) => latest.repeats && failureKey(latest) === failure);
  return row?.key ?? null;
}

export function findRun(rows: readonly ActivityRow[], executionId: string): ActivityRow | null {
  return rows.find((r) => r.kind === "run" && r.runs.some((e) => e.run.execution.execution_id === executionId)) ?? null;
}
