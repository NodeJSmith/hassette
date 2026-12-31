/**
 * What App Detail's headline says: the app not working, else its latest failed run, else its latest refused call. For a
 * stopped app, it leads with why the app isn't running and the detail line has the rest.
 */

import type { ApiWrite, TimelineEntry, TimelineResponse } from "@/api/endpoints";
import type { HeadlineTone } from "@/components/new-look/headline";
import { refusalReason, unnamedCaller } from "@/components/new-look/run-text";
import { whenInSentence, whenWords } from "@/utils/day-time";
import { lastDotSegment, sentenceEnd } from "@/utils/format";
import { calledParts, type EntityName, isRefused, type Sentence, sentenceText } from "@/utils/run-description";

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
  /** Every run in the range of the handler or job `problem` is about, and how many failed or timed out. */
  runs: { total: number; failed: number } | null;
  /** The handler or job that ran last in the range. */
  lastRun: { name: string; ts: number } | null;
  /** Why it isn't running, when it was stopped or turned off rather than broke. */
  stopped: string | null;
  /** The time range in words, such as "in the last 24 hours". */
  range: string;
  /** History up to this time was removed from the range, so nothing can be said about what ran before it. */
  removedBefore: number | null;
  /** Runs may be missing from the range: some history was lost, or whether it was couldn't be read. */
  mayBeMissing: boolean;
}

export interface HeadlineText {
  tone: HeadlineTone;
  title: string;
  detail: Sentence;
  /** How many runs failed, when the title's isn't the only one. */
  count?: string;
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

/** "`water` failed at 9:24:10 PM." */
function failedSentence({ run: { execution, handler } }: RunEntry, nowMs: number): Sentence {
  const verb = execution.status === "timed_out" ? "timed out" : "failed";
  return [
    { code: lastDotSegment(handler.handler_method) },
    ` ${verb} ${whenWords(execution.execution_start_ts, nowMs)}.`,
  ];
}

function failedCount({ total, failed }: { total: number; failed: number }): string | undefined {
  if (total < 2 || failed === 0) return undefined;
  if (failed === total) return failed === 2 ? "Both runs failed." : `All ${failed} runs failed.`;
  return `${failed} of ${total} runs failed.`;
}

/** Whether rows may be missing from a timeline page: it lists losses, or they couldn't be read. */
export function hasLosses(losses: TimelineResponse["losses"] | undefined): boolean {
  return losses === null || (losses !== undefined && losses.length > 0);
}

/** Says that the size limit removed what a list or a headline would otherwise seem to cover. */
export function removedHistoryText(removedBefore: number, nowMs: number): string {
  return `History before ${whenInSentence(removedBefore, nowMs)} was removed to stay under the size limit.`;
}

export function headlineFor(input: HeadlineInput, name: EntityName, nowMs: number): HeadlineText {
  const text = worstFirst(input, name, nowMs);
  const { notWorking, problem, stopped } = input;
  if (notWorking || !stopped) return text;
  // Not green, since it isn't working, and not red, since nothing needs doing about a problem now, as on Apps.
  // The same words as the title, but keeping the handler's name in code font.
  const happened: Sentence = problem?.kind === "failed" ? failedSentence(problem.entry, nowMs) : [text.title];
  return { ...text, tone: "neutral", title: stopped, detail: [...happened, " ", ...text.detail] };
}

/** The headline before a stopped app is taken into account. */
function worstFirst(input: HeadlineInput, name: EntityName, nowMs: number): HeadlineText {
  const { notWorking, problem, runs, lastRun, range, removedBefore, mayBeMissing } = input;
  if (notWorking) {
    const { title, message, errorType } = notWorking;
    return { tone: "bad", title, detail: errorSentence(errorType, message && sentenceEnd(message)) };
  }
  if (problem?.kind === "failed") {
    const { error_type: errorType, error_message: message } = problem.entry.run.execution;
    return {
      tone: "bad",
      title: sentenceText(failedSentence(problem.entry, nowMs)),
      detail: errorSentence(errorType, message && sentenceEnd(message)),
      count: runs ? failedCount(runs) : undefined,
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
  const detail: Sentence = [];
  if (lastRun) detail.push({ code: lastRun.name }, ` was the last to run, ${whenWords(lastRun.ts, nowMs)}.`);
  else if (mayBeMissing) detail.push("No runs found, but some may be missing.");
  else if (removedBefore === null) detail.push("Nothing ran in this time range.");
  const none = mayBeMissing ? "No failures found" : "No failures";
  if (removedBefore === null) return { tone: "good", title: `${none} ${range}.`, detail };
  detail.push(`${lastRun || mayBeMissing ? " " : ""}${removedHistoryText(removedBefore, nowMs)}`);
  return { tone: "good", title: `${none} since ${whenInSentence(removedBefore, nowMs)}.`, detail };
}
