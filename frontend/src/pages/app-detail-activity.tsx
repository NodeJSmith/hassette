/** App Detail's Activity list: the app's runs, near misses and restarts, newest first, with its filters. */

import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getTimeline, getTimelineCounts, type TimelineEntry, type TimelineShow } from "@/api/endpoints";
import { Dot, type DotTone } from "@/components/new-look/dot";
import { Dropdown, MultiDropdown } from "@/components/new-look/dropdown";
import { FilterRow, SearchBox } from "@/components/new-look/filter-row";
import { DayHeading, SectionHeading } from "@/components/new-look/new-look-page";
import { NotListed } from "@/components/new-look/not-listed";
import { OpenRow } from "@/components/new-look/open-row";
import { NothingMatches, Panel } from "@/components/new-look/panel";
import { Flag, SentenceText } from "@/components/new-look/run-text";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { ErrorAlert } from "@/components/shared/error-alert";
import { Spinner } from "@/components/shared/spinner";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { useTimeScope } from "@/hooks/use-time-scope";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { executionPath, urlKindFor } from "@/utils/app-routes";
import { clockTimeSeconds } from "@/utils/day-time";
import { lastDotSegment, pluralize } from "@/utils/format";
import type { HandlerLine } from "@/utils/handler-lines";
import { type EntityName, isFailedRun, triggerSentence } from "@/utils/run-description";
import { toggled } from "@/utils/toggle";

import { type ActivityRow, activityRows, findRun, rowsByDay, type RunEntry, runKey } from "./app-detail-activity-model";
import { OpenedMiss, OpenedRun } from "./app-detail-run";

const PAGE_SIZE = 100;
/** Near misses are saved about 30 seconds late and announced by nothing, so Activity also asks again on its own. */
const RESYNC_MS = 30_000;
const ENTRY_TYPES = ["run", "near_miss", "app", "connection", "block", "session_start", "session_end"] as const;

type CountKey = "failed" | "timed_out" | "refused" | "called" | "no_calls" | "filtered" | "cancelled";

const SHOW_OPTIONS: readonly { value: TimelineShow; text: string }[] = [
  { value: "failed", text: "Failed" },
  { value: "timed_out", text: "Timed out" },
  { value: "refused", text: "Call refused" },
  { value: "called", text: "Made calls" },
  { value: "no_calls", text: "Made no calls" },
  { value: "filtered", text: "Did not pass filter" },
  { value: "cancelled", text: "Cancelled or skipped" },
  { value: "restart", text: "Restarts" },
];

export interface ActivityFilters {
  /** The picked line's `handler_method`. */
  handler: string | null;
  show: TimelineShow[];
  search: string;
}

export function isShow(value: string): value is TimelineShow {
  return SHOW_OPTIONS.some((option) => option.value === value);
}

const ROW_CLASS =
  "relative grid-cols-[144px_20px_minmax(0,1fr)_auto] gap-x-3.5 p-2 max-mobile:grid-cols-[20px_minmax(0,1fr)]";
/** The line that joins the dots, behind them. */
const RAIL_CLASS =
  "relative before:absolute before:top-0 before:bottom-0 before:start-[175px] before:w-0.5 before:bg-[var(--look-line)] max-mobile:before:start-[17px]";

type Mark = "good" | "warn" | "bad" | "miss" | "note" | "idle";

/** Each mark's colour and size. A near miss is a ring, and a note is smaller than a run. */
const MARKS: Record<Mark, { tone: DotTone; className: string }> = {
  good: { tone: "good", className: "size-3.5 mt-[5px] ms-[3px]" },
  warn: { tone: "warn", className: "size-3.5 mt-[5px] ms-[3px]" },
  bad: { tone: "bad", className: "size-3.5 mt-[5px] ms-[3px]" },
  idle: { tone: "idle", className: "size-3.5 mt-[5px] ms-[3px]" },
  miss: {
    tone: "none",
    className:
      "size-3.5 mt-[5px] ms-[3px] bg-[var(--look-panel)] shadow-[inset_0_0_0_2px_var(--look-idle-dot),0_0_0_4px_var(--look-panel)]",
  },
  note: { tone: "idle", className: "size-2 mt-2 ms-1.5" },
};

function RowSummary({
  ts,
  dot,
  title,
  line,
  flag,
  quiet = false,
}: {
  ts: number;
  dot: Mark;
  title: React.ReactNode;
  line?: React.ReactNode;
  flag?: React.ReactNode;
  /** A near miss or a note, whose title isn't bold, so runs that did something stand out. */
  quiet?: boolean;
}) {
  return (
    <>
      <span className="text-end font-semibold max-mobile:col-start-2 max-mobile:row-start-1 max-mobile:text-start max-mobile:text-[15px]">
        {clockTimeSeconds(ts)}
      </span>
      <Dot
        tone={MARKS[dot].tone}
        className={cn("relative shadow-[0_0_0_4px_var(--look-panel)] max-mobile:row-start-1", MARKS[dot].className)}
      />
      <span className="min-w-0 max-mobile:col-start-2">
        <span className={cn("block text-[17px]", quiet ? "font-normal" : "font-semibold")}>{title}</span>
        {line && <span className="block text-[var(--look-ink-dim)]">{line}</span>}
      </span>
      <span className="text-end max-mobile:col-start-2 max-mobile:text-start">{flag}</span>
    </>
  );
}

function runSummary(runs: RunEntry[], name: EntityName, instance: string | null) {
  const [first] = runs;
  const { execution, handler } = first.run;
  const handlerName = <code>{lastDotSegment(handler.handler_method)}</code>;
  let title: React.ReactNode = handlerName;
  let dot: Mark = "good";
  let flag: React.ReactNode = null;
  const refused = runs.reduce((sum, entry) => sum + entry.run.execution.refused_call_count, 0);
  if (isFailedRun(first.run)) {
    const timedOut = execution.status === "timed_out";
    title = (
      <>
        {timedOut ? "Timed out" : "Failed"}: {handlerName}
      </>
    );
    dot = "bad";
    if (execution.error_type && !timedOut) flag = <Flag tone="bad">{execution.error_type}</Flag>;
  } else {
    if (execution.status === "cancelled") {
      title = <>{handlerName} was cancelled</>;
      dot = "idle";
    } else if (execution.status === "skipped") {
      title = <>{handlerName} was skipped</>;
      dot = "idle";
    }
    if (refused > 0) {
      dot = "warn";
      flag = <Flag tone="warn">{pluralize(refused, "call")} refused</Flag>;
    }
  }
  const total = runs.reduce((sum, entry) => sum + entry.run.call_count, 0);
  const made = total === 0 ? "Made no calls" : `Made ${pluralize(total, "call")}`;
  return (
    <RowSummary
      ts={execution.execution_start_ts}
      dot={dot}
      title={
        <>
          {title}
          {runs.length > 1 && ` ×${runs.length}`}
        </>
      }
      line={
        <>
          {instance && `${instance}. `}
          <SentenceText sentence={triggerSentence(first.run, name)} />. {made}
        </>
      }
      flag={flag}
    />
  );
}

interface RowsProps {
  rows: ActivityRow[];
  openKeys: readonly string[];
  onToggle: (key: string) => void;
  name: EntityName;
  appKey: string;
  allInstances: boolean;
}

function Rows({ rows, openKeys, onToggle, name, appKey, allInstances }: RowsProps) {
  return (
    <Panel>
      {rows.map((row) => {
        if (row.kind === "note") {
          return (
            <div key={row.key} className={RAIL_CLASS}>
              <div className={cn("grid", ROW_CLASS)} data-testid="activity-note">
                <RowSummary
                  quiet
                  ts={row.ts}
                  dot="note"
                  title={allInstances && row.instance ? `${row.text} (${row.instance})` : row.text}
                  line={row.detail}
                />
              </div>
            </div>
          );
        }
        const open = openKeys.includes(row.key);
        if (row.kind === "miss") {
          const { handler, instance_name: instance } = row.entry;
          return (
            <div key={row.key} className={RAIL_CLASS}>
              <OpenRow
                open={open}
                onToggle={() => onToggle(row.key)}
                className={ROW_CLASS}
                testId="activity-miss"
                summary={
                  <RowSummary
                    quiet
                    ts={row.ts}
                    dot="miss"
                    title={
                      <>
                        <code>{lastDotSegment(handler.handler_method)}</code> did not pass filter
                      </>
                    }
                    line={allInstances ? instance : undefined}
                  />
                }
              >
                <OpenedMiss entry={row.entry} name={name} />
              </OpenRow>
            </div>
          );
        }
        const [first] = row.runs;
        const { kind, id } = first.run.handler;
        const from = executionPath(appKey, urlKindFor(kind), id, first.run.execution.execution_id ?? "", {
          instance: allInstances ? null : first.instance_name,
        });
        return (
          <div key={row.key} className={RAIL_CLASS}>
            <OpenRow
              open={open}
              onToggle={() => onToggle(row.key)}
              className={ROW_CLASS}
              testId="activity-run"
              summary={runSummary(row.runs, name, allInstances ? first.instance_name : null)}
            >
              <OpenedRun runs={row.runs} name={name} from={from} />
            </OpenRow>
          </div>
        );
      })}
    </Panel>
  );
}

interface ActivityProps {
  appKey: string;
  instanceName: string | undefined;
  lines: readonly HandlerLine[];
  name: EntityName;
  nowMs: number;
  filters: ActivityFilters;
  onFilter: (filters: Partial<ActivityFilters>) => void;
  /** A run that's listed whatever the list leaves out: the one a link named, else the one the headline is about. */
  pinned: RunEntry | null;
  allInstances: boolean;
}

export function Activity({
  appKey,
  instanceName,
  lines,
  name,
  nowMs,
  filters,
  onFilter,
  pinned,
  allInstances,
}: ActivityProps) {
  const { handler, show, search } = filters;
  const scope = useTimeScope();
  const query = search.trim();
  const timeline = useInfiniteQuery({
    queryKey: queryKeys.timeline.base(appKey, instanceName, [...scope.key, handler, show.join(), query]),
    queryFn: ({ pageParam, signal }) =>
      getTimeline(
        {
          appKey,
          instanceName,
          since: scope.since(),
          include: ENTRY_TYPES,
          handler: handler ? [handler] : undefined,
          show,
          search: query || undefined,
          routine: handler !== null,
          missReason: "filter",
          limit: PAGE_SIZE,
          cursor: pageParam,
        },
        signal,
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    placeholderData: (previous) => previous,
    enabled: scope.ready,
    refetchInterval: RESYNC_MS,
  });
  const counts = useScopedQuery(
    queryKeys.timelineCounts.base(appKey, instanceName),
    (since, signal) => getTimelineCounts(appKey, instanceName, since, signal),
    { refetchInterval: RESYNC_MS },
  );

  const unfiltered = handler === null && show.length === 0 && !query;
  const listed: TimelineEntry[] = timeline.data?.pages.flatMap((page) => page.entries) ?? [];
  if (
    pinned &&
    unfiltered &&
    !listed.some((entry) => entry.type === "run" && runKey(entry.run) === runKey(pinned.run))
  ) {
    const after = listed.findIndex((entry) => entry.ts < pinned.ts);
    listed.splice(after === -1 ? listed.length : after, 0, pinned);
  }
  const rows = activityRows(listed, name);
  const pinnedId = pinned?.run.execution.execution_id;
  const defaultOpen = pinnedId ? findRun(rows, pinnedId) : null;
  // `undefined` until the reader opens or closes a row; until then the pinned run is the open one.
  const [openRows, setOpenRows] = useState<string[] | undefined>(undefined);
  const openKeys = openRows ?? (defaultOpen ? [defaultOpen] : []);

  const handlers = counts.data?.handlers ?? [];
  const picked = handlers.filter((entry) => handler === null || entry.handler_method === handler);
  const sum = (key: CountKey) => picked.reduce((total, entry) => total + entry[key], 0);
  const showOptions = SHOW_OPTIONS.map((option) => ({
    ...option,
    count: option.value === "restart" ? (counts.data?.restarts ?? 0) : sum(option.value),
  }));
  // "All" counts what the unfiltered list holds, so it leaves routine runs out; picking a handler lists its too.
  const handlerOptions = [
    { value: "", text: "All", count: handlers.reduce((total, entry) => total + entry.runs - entry.routine, 0) },
    ...lines.map((line) => ({
      value: line.method,
      text: line.name,
      count: handlers
        .filter((entry) => entry.handler_method === line.method)
        // Near misses get rows too, so a handler that only has those can still be picked.
        .reduce((total, entry) => total + entry.runs + entry.filtered, 0),
    })),
  ];
  const routine = new Map<string, number>();
  for (const entry of handlers) {
    if (entry.routine > 0) routine.set(entry.handler_method, (routine.get(entry.handler_method) ?? 0) + entry.routine);
  }
  const notListed = unfiltered
    ? [...routine].map(([method, count]) => ({
        key: method,
        text: (
          <>
            {count} of <code>{lastDotSegment(method)}</code>
          </>
        ),
        onSelect: () => onFilter({ handler: method }),
      }))
    : [];
  const losses = Object.values(timeline.data?.pages[0]?.live_losses ?? {}).reduce((total, n) => total + n, 0);
  const found = rows.some((row) => row.kind !== "note") || (show.includes("restart") && rows.length > 0);

  let list: React.ReactNode;
  if (timeline.isError) {
    list = <ErrorAlert data-testid="activity-error">Couldn't read the activity: {timeline.error.message}</ErrorAlert>;
  } else if (!timeline.data) {
    list = <Spinner />;
  } else {
    list = (
      <>
        {/* Unfiltered, a list of only starts and restarts speaks for itself. */}
        {!found && (!unfiltered || rows.length === 0) && (
          <NothingMatches>
            {unfiltered ? "Nothing ran in this time range." : "Nothing matches in this time range."}
          </NothingMatches>
        )}
        {rowsByDay(rows, nowMs).map(([day, dayRows]) => (
          <section key={day}>
            <DayHeading>{day}</DayHeading>
            <Rows
              rows={dayRows}
              openKeys={openKeys}
              onToggle={(key) => setOpenRows(toggled(openKeys, key))}
              name={name}
              appKey={appKey}
              allInstances={allInstances}
            />
          </section>
        ))}
        {timeline.hasNextPage && (
          <button
            type="button"
            className={cn(TEXT_LINK_CLASS, "mt-2 min-h-11 px-2")}
            disabled={timeline.isFetchingNextPage}
            onClick={() => void timeline.fetchNextPage()}
          >
            {timeline.isFetchingNextPage ? "Loading…" : "Show older"}
          </button>
        )}
      </>
    );
  }

  return (
    <div data-testid="activity">
      <SectionHeading>Activity</SectionHeading>
      <FilterRow>
        <Dropdown
          label="Handler"
          options={handlerOptions}
          value={handler ?? ""}
          defaultValue=""
          onChange={(value) => onFilter({ handler: value || null })}
          testId="activity-handler"
        />
        <MultiDropdown
          label="Show"
          noun="kinds"
          options={showOptions}
          values={show}
          onChange={(values) => onFilter({ show: values })}
          testId="activity-show"
        />
        {!unfiltered && (
          <button
            type="button"
            className={cn(TEXT_LINK_CLASS, "min-h-11 px-1.5")}
            onClick={() => onFilter({ handler: null, show: [], search: "" })}
          >
            Clear
          </button>
        )}
        <SearchBox
          value={search}
          onChange={(value) => onFilter({ search: value })}
          label="Search activity"
          testId="activity-search"
        />
      </FilterRow>
      <NotListed lead="routine runs with no problems" items={notListed} />
      {losses > 0 && (
        <p className="mt-0 mb-2.5 text-[15px] text-[var(--look-ink-dim)]">
          Some records have been lost since Hassette started, so rows may be missing.
        </p>
      )}
      {list}
    </div>
  );
}
