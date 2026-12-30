import { useState } from "react";

import { LogsAroundLink } from "@/components/new-look/logs-around-link";
import { DayHeading } from "@/components/new-look/new-look-page";
import { OpenRow } from "@/components/new-look/open-row";
import { Panel } from "@/components/new-look/panel";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { cn } from "@/lib/utils";
import { clockTimeSeconds, dayLabel } from "@/utils/day-time";

import type { ActivityEntry } from "./activity-model";
import { CodeText } from "./code-text";
import { Dot, type DotTone } from "./dot";

/** How many activity entries show before "Show more". */
const PAGE_SIZE = 40;

/** A thing that went as it should, like a restart, gets no dot. */
const TONE: Record<ActivityEntry["level"], DotTone> = { info: "none", warning: "warn", error: "bad" };

interface EventRowProps {
  entry: ActivityEntry;
  open: boolean;
  onToggle: () => void;
  /** Says the day beside the time, where no heading does. */
  day?: string;
  /** Leaves out who it happened to, under a row that's already about one thing. */
  unnamed?: boolean;
}

function EventRow({ entry, open, onToggle, day, unnamed = false }: EventRowProps) {
  return (
    <OpenRow
      open={open}
      onToggle={onToggle}
      testId="diag-event"
      className={cn(
        "gap-x-3.5 px-2 py-[7px] max-mobile:grid-cols-[10px_auto_minmax(0,1fr)] max-mobile:gap-x-2",
        unnamed ? "grid-cols-[112px_10px_minmax(0,1fr)]" : "grid-cols-[112px_10px_140px_minmax(0,1fr)]",
      )}
      summary={
        <>
          <span className="text-end text-[15px] leading-6 whitespace-nowrap text-[var(--look-ink-dim)] max-mobile:col-start-2 max-mobile:row-start-1 max-mobile:text-start">
            {day && <span className="block max-mobile:me-1.5 max-mobile:inline">{day}</span>}
            {clockTimeSeconds(entry.ts)}
          </span>
          <Dot tone={TONE[entry.level]} className="mt-[7px] max-mobile:col-start-1 max-mobile:row-start-1" />
          {!unnamed && (
            <span className="min-w-0 text-[var(--look-ink-dim)] max-mobile:text-[15px] max-mobile:font-semibold">
              {entry.who}
            </span>
          )}
          <span className="min-w-0 max-mobile:col-start-2 max-mobile:col-end-[-1]">
            <CodeText text={entry.text} />
          </span>
        </>
      }
    >
      <div className={cn("pe-2 pt-0.5 pb-4 text-[15px] max-mobile:ps-[26px]", unnamed ? "ps-[150px]" : "ps-[166px]")}>
        <p className="m-0">
          <CodeText text={entry.meaning} />
        </p>
        {entry.detail && (
          <pre className="mt-1.5 mb-2.5 overflow-x-auto rounded-lg bg-[var(--look-page)] px-3.5 py-3 font-[family-name:var(--font-mono)] text-[13px] leading-[1.55] whitespace-pre-wrap">
            {entry.detail}
          </pre>
        )}
        <p className="mt-1.5 mb-0">
          <LogsAroundLink at={entry.ts} />
        </p>
      </div>
    </OpenRow>
  );
}

interface EventRowsProps {
  entries: ActivityEntry[];
  withDay?: (ts: number) => string;
  unnamed?: boolean;
}

/** Rows that open in place, one open at a time. */
export function EventRows({ entries, withDay, unnamed }: EventRowsProps) {
  const [open, setOpen] = useState<string | null>(null);
  return entries.map((entry) => (
    <EventRow
      key={entry.key}
      entry={entry}
      day={withDay?.(entry.ts)}
      unnamed={unnamed}
      open={open === entry.key}
      onToggle={() => setOpen(open === entry.key ? null : entry.key)}
    />
  ));
}

interface ShowMoreProps {
  hidden: number;
  /** How many one press adds. */
  pageSize: number;
  onClick: () => void;
}

export function ShowMore({ hidden, pageSize, onClick }: ShowMoreProps) {
  if (hidden <= 0) return null;
  return (
    <button type="button" className={cn(TEXT_LINK_CLASS, "mt-2 ms-2 min-h-11")} onClick={onClick}>
      Show {Math.min(hidden, pageSize)} more
    </button>
  );
}

/** The activity, split by day, newest first. */
export function EventList({ entries, nowMs }: { entries: ActivityEntry[]; nowMs: number }) {
  const [shown, setShown] = useState(PAGE_SIZE);
  const listed = entries.slice(0, shown);
  const days = [...new Set(listed.map((entry) => dayLabel(entry.ts, nowMs)))];

  return (
    <>
      {days.map((day) => (
        <section key={day}>
          <DayHeading>{day}</DayHeading>
          <Panel>
            <EventRows entries={listed.filter((entry) => dayLabel(entry.ts, nowMs) === day)} />
          </Panel>
        </section>
      ))}
      <ShowMore hidden={entries.length - shown} pageSize={PAGE_SIZE} onClick={() => setShown(shown + PAGE_SIZE)} />
    </>
  );
}
