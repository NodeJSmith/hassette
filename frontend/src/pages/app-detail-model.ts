/** What App Detail's headline says: the app not working, else its latest failed run, else its latest refused call. */

import type { ApiWrite, TimelineEntry } from "@/api/endpoints";
import type { HeadlineTone } from "@/components/new-look/headline";
import { refusalReason, unnamedCaller } from "@/components/new-look/run-text";
import { clockTimeSeconds, dayName, momentText } from "@/utils/day-time";
import { lastDotSegment, pluralize, sentenceEnd } from "@/utils/format";
import { calledParts, type EntityName, isRefused, type Sentence } from "@/utils/run-description";

import type { RunEntry } from "./app-detail-activity-model";

export interface NotWorking {
  title: string;
  message: string | null;
  errorType?: string | null;
}

export type Problem = { kind: "failed"; entry: RunEntry } | { kind: "refused"; call: ApiWrite; entry: RunEntry | null };

export interface HeadlineInput {
  /** The app, or the picked instance, isn't up. */
  notWorking: NotWorking | null;
  problem: Problem | null;
  /** Failed and timed-out runs in the range. */
  failedRuns: number;
  /** The handler or job that ran last in the range. */
  lastRun: { name: string; ts: number } | null;
  /** Why it isn't running, when it was stopped or turned off rather than broke. */
  stopped: string | null;
  /** The time range in words, such as "in the last 24 hours". */
  range: string;
}

export interface HeadlineText {
  tone: HeadlineTone;
  title: string;
  detail: Sentence;
}

/** "at 3:22:09 PM" today, else "yesterday at 3:22:09 PM" or "on Dec 24 at 3:22:09 PM". */
export function whenWords(ts: number, nowMs: number): string {
  const time = clockTimeSeconds(ts);
  return dayName(ts, nowMs) === "Today" ? `at ${time}` : momentText(ts, nowMs, time);
}

/** The latest failed run, else the latest refused call, from the two lookups the page makes for them. */
export function problemFrom(failed: readonly TimelineEntry[], refused: readonly TimelineEntry[]): Problem | null {
  const failedRun = failed.find((entry) => entry.type === "run");
  if (failedRun) return { kind: "failed", entry: failedRun };
  // Runs are listed by when they started, so a later refusal can sit in an earlier one.
  const [latest] = refused
    .flatMap((entry) =>
      entry.type === "run" ? entry.run.calls.filter(isRefused).map((call) => ({ call, entry })) : [],
    )
    .sort((a, b) => b.call.sent_ts - a.call.sent_ts);
  // A call no listed run stands for, such as one made in `on_initialize`, is listed as a write.
  const alone = refused.find((entry) => entry.type === "write");
  if (alone?.type === "write" && (!latest || alone.write.sent_ts > latest.call.sent_ts)) {
    return { kind: "refused", call: alone.write, entry: null };
  }
  return latest ? { kind: "refused", ...latest } : null;
}

function refusedTitle(call: ApiWrite, entry: RunEntry | null, nowMs: number): string {
  const total = entry?.run.call_count ?? 1;
  const refused = entry?.run.execution.refused_call_count ?? 1;
  const count = total > 1 ? `${refused} of ${total} calls` : "a call";
  const when = whenWords(call.sent_ts, nowMs);
  if (call.outcome === "rejected") return `Home Assistant refused ${count} ${when}.`;
  const what = call.outcome === "not_sent" ? "never sent" : "not answered";
  const subject = total > 1 ? `${count} ${refused === 1 ? "was" : "were"}` : "A call was";
  return `${subject} ${what} ${when}.`;
}

/** "`ValueError`: the message", with whichever parts are on record. */
function errorSentence(type: string | null | undefined, message: string | null | undefined): Sentence {
  const detail: Sentence = type ? [{ code: type }] : [];
  if (message) detail.push(`${type ? ": " : ""}${message}`);
  return detail;
}

export function headlineFor(input: HeadlineInput, name: EntityName, nowMs: number): HeadlineText {
  const { notWorking, problem, failedRuns, lastRun, stopped, range } = input;
  if (notWorking) {
    const { title, message, errorType } = notWorking;
    return { tone: "bad", title, detail: errorSentence(errorType, message && sentenceEnd(message)) };
  }
  if (problem?.kind === "failed") {
    const { execution, handler } = problem.entry.run;
    const verb = execution.status === "timed_out" ? "timed out" : "failed";
    const detail = errorSentence(execution.error_type, execution.error_message);
    if (failedRuns > 1)
      detail.push(`${detail.length > 0 ? ". " : ""}The latest of ${pluralize(failedRuns, "failed run")}.`);
    return {
      tone: "bad",
      title: `${lastDotSegment(handler.handler_method)} ${verb} ${whenWords(execution.execution_start_ts, nowMs)}.`,
      detail,
    };
  }
  if (problem?.kind === "refused") {
    const { call, entry } = problem;
    const caller: Sentence = entry
      ? [{ code: lastDotSegment(entry.run.handler.handler_method) }, " "]
      : [`${unnamedCaller(call)}: `];
    return {
      tone: "warn",
      title: refusedTitle(call, entry, nowMs),
      detail: [...caller, ...calledParts([call], 1, name), `. ${sentenceEnd(refusalReason(call))}`],
    };
  }
  const detail: Sentence = stopped ? [`${stopped} `] : [];
  if (lastRun) detail.push({ code: lastRun.name }, ` was the last to run, ${whenWords(lastRun.ts, nowMs)}.`);
  else detail.push("Nothing ran in this time range.");
  return { tone: "good", title: `No failures ${range}.`, detail };
}
