import { Link } from "wouter";

import type { LogEntry } from "@/api/endpoints";
import { LogsAroundLink } from "@/components/new-look/logs-around-link";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { useCopy } from "@/components/shared/copy-button";
import { cn } from "@/lib/utils";
import { logEntryExecutionHref } from "@/utils/app-routes";
import { clockTimeSeconds, dayLabel } from "@/utils/day-time";

import { functionRole, lineText } from "./logs-model";

interface LogRowProps {
  entry: LogEntry;
  /** The app's name, or "Hassette". */
  appName: string;
  /** Which instance wrote it, when that needs saying. */
  instance: string | null;
  /** Shows the function in place of the app, where one app is picked or a heading already names it. */
  byFunction: boolean;
  /** Says which day beside the time, under a heading that mixes days. */
  withDay: boolean;
  /** A line of the moment being looked at. */
  marked: boolean;
  open: boolean;
  onToggle: () => void;
  nowMs: number;
}

/** Sets what goes under a line in from its time, as the mock-up does. */
export const LINE_INDENT_CLASS = "ps-[166px] max-mobile:ps-[26px]";

const LEVEL_DOT: Partial<Record<LogEntry["level"], string>> = {
  WARNING: "bg-[var(--look-warn-dot)]",
  ERROR: "bg-[var(--look-bad-dot)]",
  CRITICAL: "bg-[var(--look-bad-dot)]",
};

const LEVEL_TEXT: Partial<Record<LogEntry["level"], string>> = {
  WARNING: "text-[var(--look-warn)]",
  ERROR: "text-[var(--look-bad)]",
  CRITICAL: "text-[var(--look-bad)]",
};

/** Info is nearly every line, so only the others are named. */
const LEVEL_WORD: Partial<Record<LogEntry["level"], string>> = {
  DEBUG: "Debug",
  WARNING: "Warning",
  ERROR: "Error",
  CRITICAL: "Critical",
};

export function LogRow({ entry, appName, instance, byFunction, withDay, marked, open, onToggle, nowMs }: LogRowProps) {
  const fn = functionRole(entry);
  const day = dayLabel(entry.timestamp, nowMs);
  const word = LEVEL_WORD[entry.level];

  return (
    <div
      className={cn("border-t border-[var(--look-line)] first:border-t-0", marked && "bg-[var(--look-accent-bg)]")}
      data-testid="log-line"
      data-marked={marked || undefined}
    >
      <button
        type="button"
        className="grid w-full cursor-pointer grid-cols-[112px_10px_168px_minmax(0,1fr)] gap-x-3.5 border-0 bg-transparent px-2 py-[7px] text-start text-[var(--look-ink)] hover:bg-[var(--look-hover)] max-mobile:grid-cols-[10px_auto_minmax(0,1fr)] max-mobile:gap-x-2"
        aria-expanded={open}
        onClick={onToggle}
      >
        <span className="text-end text-[15px] leading-6 whitespace-nowrap text-[var(--look-ink-dim)] max-mobile:col-start-2 max-mobile:row-start-1 max-mobile:text-start">
          {withDay && day !== "Today" && <span className="block max-mobile:me-1.5 max-mobile:inline">{day}</span>}
          {clockTimeSeconds(entry.timestamp)}
        </span>
        <span
          className={cn(
            "mt-[7px] size-2.5 rounded-full max-mobile:col-start-1 max-mobile:row-start-1",
            LEVEL_DOT[entry.level],
          )}
          aria-hidden="true"
        />
        <span className="min-w-0 text-[var(--look-ink-dim)] max-mobile:text-[15px] max-mobile:font-semibold">
          {/* No tint: the whole column is names from code. */}
          {byFunction ? fn && <code className="!bg-transparent !p-0 !text-inherit">{fn.name}</code> : appName}
          {instance && (
            <span className="block text-sm font-normal max-mobile:ms-1.5 max-mobile:inline" data-testid="log-instance">
              {instance}
            </span>
          )}
        </span>
        <span
          className={cn(
            "min-w-0 max-mobile:col-start-2 max-mobile:col-end-[-1]",
            entry.level === "DEBUG" && "text-[var(--look-ink-dim)]",
          )}
        >
          {word && <b className={cn("font-semibold", LEVEL_TEXT[entry.level])}>{word} </b>}
          {entry.message}
        </span>
      </button>
      {open && <LogDetail entry={entry} appName={appName} marked={marked} />}
    </div>
  );
}

/** What an opened line adds: its traceback, where it was written, and where to go from it. */
function LogDetail({ entry, appName, marked }: { entry: LogEntry; appName: string; marked: boolean }) {
  const fn = functionRole(entry);
  const runHref = logEntryExecutionHref(entry);
  const source = entry.lineno ? `${entry.logger_name}:${entry.lineno}` : entry.logger_name;

  return (
    <div className={cn("pe-2 pt-0.5 pb-4 text-[15px]", LINE_INDENT_CLASS)} data-testid="log-line-detail">
      {entry.exc_info && (
        <pre className="my-1.5 mb-2.5 overflow-x-auto rounded-lg bg-[var(--look-page)] px-3.5 py-3 font-[family-name:var(--font-mono)] text-[13px] leading-[1.55] whitespace-pre-wrap">
          {entry.exc_info}
        </pre>
      )}
      <p className="m-0 flex flex-wrap items-center gap-x-[18px] gap-y-1">
        {fn && (
          <span>
            <span className="text-[var(--look-ink-dim)]">{fn.role}</span> <code>{fn.name}</code>
          </span>
        )}
        <span className="text-[var(--look-ink-dim)]">
          <code>{source}</code>
        </span>
      </p>
      <p className="mt-1.5 mb-0 flex flex-wrap items-center gap-x-[18px] gap-y-1">
        {runHref && (
          <Link href={runHref} className={TEXT_LINK_CLASS}>
            Open this run
          </Link>
        )}
        {!marked && (
          // Outside a run there's nothing else to mark, so the line itself is.
          <LogsAroundLink
            at={entry.timestamp}
            executionId={entry.execution_id}
            lineId={entry.execution_id ? null : entry.id}
          />
        )}
        <CopyLine text={lineText(entry, appName)} />
      </p>
    </div>
  );
}

function CopyLine({ text }: { text: string }) {
  const { copied, copy } = useCopy(text);
  return (
    <button type="button" className={TEXT_LINK_CLASS} onClick={() => void copy()}>
      {copied ? "Copied" : "Copy"}
    </button>
  );
}
