import { Link } from "wouter";

import { Headline } from "@/components/new-look/headline";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { cn } from "@/lib/utils";
import { clockTime, dayLabel } from "@/utils/day-time";

import type { LogHeadline } from "./logs-model";

const LINK_CLASS = cn(TEXT_LINK_CLASS, "font-semibold whitespace-nowrap");

interface LatestHeadlineProps {
  headline: LogHeadline;
  /** Filters the list to what the headline counts. */
  onShow: (level: "error" | "warning") => void;
}

/** What Logs says first: the worst thing logged in the range. */
export function LatestHeadline({ headline, onShow }: LatestHeadlineProps) {
  const { latest, also, show } = headline;
  return (
    <Headline
      tone={headline.tone}
      title={headline.title}
      detail={
        <>
          {latest && (
            <>
              {latest.lead ? `${latest.lead}${latest.from ? " from " : " "}` : latest.from ? "From " : "It was "}
              {latest.from && (latest.fromIsCode ? <code>{latest.from}</code> : latest.from)} {latest.when}.{" "}
            </>
          )}
          {also}
          {show && (
            <>
              {" "}
              <button type="button" className={LINK_CLASS} onClick={() => onShow(show)}>
                {show === "error" ? "Show errors" : "Show warnings"}
              </button>
            </>
          )}
        </>
      }
    />
  );
}

/** The run or line a "Logs around this time" view was opened for. */
export interface MomentSubject {
  /** A run: the function and what it is, when the run logged enough to say. */
  run: { role: string; name: string; appName: string; instance: string | null } | null;
  /** How many of the run's lines there are to mark; unset when no run was asked about. */
  runLineCount?: number;
  /** A line written outside a run: who wrote it, when it's on screen. */
  line?: { appName: string | null };
}

interface MomentHeadlineProps {
  at: number;
  subject: MomentSubject;
  /** Where the reader came from, when that was a run. */
  from: string | null;
  nowMs: number;
}

function ownLines(count: number): string {
  if (count === 0) return "It logged nothing.";
  return count === 1 ? "Its line is marked in blue." : `Its ${count} lines are marked in blue.`;
}

export function MomentHeadline({ at, subject, from, nowMs }: MomentHeadlineProps) {
  const day = dayLabel(at, nowMs);
  const when = day === "Today" || day === "Yesterday" ? day.toLowerCase() : `on ${day}`;
  const { run, runLineCount, line } = subject;

  let detail = <>Every app’s lines from 5 minutes before to 5 minutes after.</>;
  if (run) {
    detail = (
      <>
        {run.role} <code>{run.name}</code> ran in {run.appName}
        {run.instance && ` (${run.instance})`}. {ownLines(runLineCount ?? 0)}
      </>
    );
  } else if (runLineCount !== undefined) {
    detail = <>{runLineCount ? ownLines(runLineCount) : "The run logged nothing."}</>;
  } else if (line) {
    detail = <>{line.appName ? `A line from ${line.appName}` : "One line"} is marked in blue.</>;
  }

  return (
    <Headline
      tone="moment"
      title={`Around ${clockTime(at)} ${when}`}
      detail={
        <>
          {detail}{" "}
          <Link href="/logs" className={cn(LINK_CLASS, "me-3.5")}>
            Go to the latest logs
          </Link>
          {from && (
            <Link href={from} className={LINK_CLASS}>
              Back to the run
            </Link>
          )}
        </>
      }
    />
  );
}
