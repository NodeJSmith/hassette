/** App Detail's Activity list: the app's runs, near misses and restarts, newest first, with its filters. */

import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Link } from "wouter";

import { type AppRun, getTimeline, getTimelineCounts, type TimelineEntry, type TimelineShow } from "@/api/endpoints";
import { Dot, type DotTone } from "@/components/new-look/dot";
import { Dropdown, MultiDropdown } from "@/components/new-look/dropdown";
import { FilterRow, SearchBox } from "@/components/new-look/filter-row";
import { DayHeading, SectionHeading } from "@/components/new-look/new-look-page";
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
import { clockTimeSeconds, whenWords } from "@/utils/day-time";
import { lastDotSegment, pluralize } from "@/utils/format";
import { type HandlerLine, watchedAttributes } from "@/utils/handler-lines";
import { type EntityName, isFailedRun, type Sentence, triggerSentence } from "@/utils/run-description";

import {
  type ActivityRow,
  activityRows,
  findOpened,
  findRun,
  type Opened,
  openedRow,
  type PinnedRun,
  rowsByDay,
  type RunEntry,
  withPinned,
} from "./app-detail-activity-model";
import { hasLosses, removedHistoryText } from "./app-detail-model";
import { FailureRepeats, QuickRepeats } from "./app-detail-repeats";
import { OpenedMiss, OpenedRun } from "./app-detail-run";

const PAGE_SIZE = 100;
/** Near misses are saved about 30 seconds late and announced by nothing, so Activity also asks again on its own. */
const RESYNC_MS = 30_000;
const ENTRY_TYPES = ["run", "near_miss", "app", "connection", "block", "session_start", "session_end"] as const;

const SHOW_OPTIONS: readonly { value: TimelineShow; text: string }[] = [
  { value: "failed", text: "Failed" },
  { value: "timed_out", text: "Timed out" },
  { value: "refused", text: "Call refused" },
  { value: "called", text: "Made calls" },
  { value: "no_calls", text: "Made no calls" },
  { value: "near_miss", text: "Did not pass filter" },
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

/** `OPENED_INDENT` lines opened rows up with the text column, so change the two together. */
const ROW_CLASS =
  "grid-cols-[108px_14px_minmax(0,1fr)_auto_16px] items-baseline gap-x-3.5 px-2 py-2.5 max-mobile:grid-cols-[10px_minmax(0,1fr)_16px] max-mobile:gap-x-2.5";

type Mark = "good" | "warn" | "bad" | "miss" | "note";

/** Each mark's colour. A near miss is a ring. */
const MARKS: Record<Mark, { tone: DotTone; className?: string }> = {
  good: { tone: "good" },
  warn: { tone: "warn" },
  bad: { tone: "bad" },
  miss: { tone: "none", className: "shadow-[inset_0_0_0_2px_var(--look-idle-dot)]" },
  note: { tone: "idle" },
};

interface RowSummaryProps {
  ts: number;
  mark: Mark;
  title: ReactNode;
  line?: ReactNode;
  flag?: ReactNode;
  /** `undefined` for a row that doesn't open. */
  open?: boolean;
}

function RowSummary({ ts, mark, title, line, flag, open }: RowSummaryProps) {
  return (
    <>
      <span className="text-end text-[15px] text-[var(--look-ink-dim)] max-mobile:col-start-2 max-mobile:row-start-2 max-mobile:text-start">
        {clockTimeSeconds(ts)}
      </span>
      <Dot tone={MARKS[mark].tone} className={cn("max-mobile:row-start-1", MARKS[mark].className)} />
      <span className="min-w-0 max-mobile:col-start-2 max-mobile:row-start-1">
        <span className="block">{title}</span>
        {line && <span className="block text-[var(--look-ink-dim)]">{line}</span>}
      </span>
      <span className="text-end text-[15px] max-mobile:col-start-2 max-mobile:text-start">{flag}</span>
      {open !== undefined && (
        <ChevronRight
          size={16}
          className={cn(
            "self-center text-[var(--look-ink-dim)] max-mobile:col-start-3 max-mobile:row-start-1",
            open && "rotate-90",
          )}
          aria-hidden="true"
        />
      )}
    </>
  );
}

/** The handler as a row's title, which is bold. In a sentence it's `HandlerName`, in code font. */
const HandlerTitle = ({ method }: { method: string }) => <b className="font-semibold">{lastDotSegment(method)}</b>;

/** What a run's handler did, beyond its name: nothing for one that finished. */
function resultWords(run: AppRun, count: number): string | null {
  const times = count > 1 ? ` ${count} times` : "";
  switch (run.execution.status) {
    case "error":
      return `failed${times}`;
    case "timed_out":
      return `timed out${times}`;
    case "cancelled":
      return "was cancelled";
    case "skipped":
      return "was skipped";
    case "success":
      return null;
  }
}

interface RunSummaryProps {
  runs: RunEntry[];
  trigger: Sentence;
  /** Named when the list covers several. */
  instance: string | null;
  nowMs: number;
  open: boolean;
}

function RunSummary({ runs, trigger, instance, nowMs, open }: RunSummaryProps) {
  const [{ run, repeats }] = runs;
  const { execution, handler } = run;
  const failed = isFailedRun(run);
  const refused = runs.reduce((sum, entry) => sum + entry.run.execution.refused_call_count, 0);
  const total = runs.reduce((sum, entry) => sum + entry.run.call_count, 0);
  const count = repeats?.count ?? runs.length;
  const result = resultWords(run, count);
  const calls = total === 0 ? "no calls" : pluralize(total, "call");

  let mark: Mark = "good";
  let flag: ReactNode = null;
  if (failed) {
    mark = "bad";
    if (execution.error_type && execution.status !== "timed_out") flag = <Flag tone="bad">{execution.error_type}</Flag>;
  } else if (refused > 0) {
    mark = "warn";
    flag = <Flag tone="warn">{pluralize(refused, "call")} refused</Flag>;
  } else if (result) {
    mark = "note";
  }
  return (
    <RowSummary
      ts={execution.execution_start_ts}
      mark={mark}
      open={open}
      title={
        <>
          <HandlerTitle method={handler.handler_method} />
          {result && <> {failed ? <Flag tone="bad">{result}</Flag> : result}</>}
          {!failed && count > 1 && ` ×${count}`}
          {instance && <span className="text-[var(--look-ink-dim)]"> {instance}</span>}
        </>
      }
      line={
        <>
          <SentenceText sentence={trigger} />. {repeats ? "The latest made" : "Made"} {calls}
          {repeats && `. First ${whenWords(repeats.first_ts, nowMs)}`}
        </>
      }
      flag={flag}
    />
  );
}

interface OpenedRowProps {
  row: Extract<ActivityRow, { kind: "run" }>;
  scopeKey: string;
  nowMs: number;
  /** What opens for one run. */
  children: (entry: RunEntry) => ReactNode;
}

/** What opens under a row of runs: the only one, or a stepper through them. */
function OpenedRow({ row: { runs }, scopeKey, nowMs, children }: OpenedRowProps) {
  const [first] = runs;
  if (first.repeats) {
    return (
      <FailureRepeats key={scopeKey} latest={first} nowMs={nowMs}>
        {children}
      </FailureRepeats>
    );
  }
  if (runs.length > 1) {
    return (
      <QuickRepeats runs={runs} nowMs={nowMs}>
        {children}
      </QuickRepeats>
    );
  }
  return children(first);
}

interface RowsProps {
  rows: ActivityRow[];
  /** The time range. A new one has other failures to step through, so stepping starts over. */
  scopeKey: string;
  openKeys: readonly string[];
  onToggle: (row: ActivityRow) => void;
  name: EntityName;
  attributes: ReadonlyMap<number, string>;
  nowMs: number;
  appKey: string;
  allInstances: boolean;
}

function Rows({ rows, scopeKey, openKeys, onToggle, name, attributes, nowMs, appKey, allInstances }: RowsProps) {
  const attributeOf = ({ kind, id }: RunEntry["run"]["handler"]) =>
    kind === "handler" ? (attributes.get(id) ?? null) : null;

  const openedRun = (entry: RunEntry) => {
    const { handler, execution } = entry.run;
    const instance = allInstances ? null : entry.instance_name;
    const from = executionPath(appKey, urlKindFor(handler.kind), handler.id, execution.execution_id ?? "", {
      instance,
    });
    return <OpenedRun entry={entry} name={name} attribute={attributeOf(handler)} from={from} />;
  };

  return (
    <Panel>
      {rows.map((row) => {
        if (row.kind === "note") {
          return (
            <div
              key={row.key}
              className={cn("grid border-t border-[var(--look-line)] first:border-t-0", ROW_CLASS)}
              data-testid="activity-note"
            >
              <RowSummary
                ts={row.ts}
                mark="note"
                title={allInstances && row.instance ? `${row.text} (${row.instance})` : row.text}
                line={row.detail}
              />
            </div>
          );
        }
        const open = openKeys.includes(row.key);
        if (row.kind === "miss") {
          const { handler, instance_name: instance } = row.entry;
          return (
            <OpenRow
              key={row.key}
              open={open}
              onToggle={() => onToggle(row)}
              className={ROW_CLASS}
              testId="activity-miss"
              summary={
                <RowSummary
                  ts={row.ts}
                  mark="miss"
                  open={open}
                  title={
                    <>
                      <code>{lastDotSegment(handler.handler_method)}</code> did not pass filter
                    </>
                  }
                  line={allInstances ? instance : undefined}
                />
              }
            >
              <OpenedMiss entry={row.entry} name={name} attribute={attributeOf(handler)} />
            </OpenRow>
          );
        }
        const [first] = row.runs;
        return (
          <OpenRow
            key={row.key}
            open={open}
            onToggle={() => onToggle(row)}
            className={ROW_CLASS}
            testId="activity-run"
            summary={
              <RunSummary
                runs={row.runs}
                trigger={triggerSentence(first.run, name, attributeOf(first.run.handler))}
                instance={allInstances ? first.instance_name : null}
                nowMs={nowMs}
                open={open}
              />
            }
          >
            <OpenedRow row={row} scopeKey={scopeKey} nowMs={nowMs}>
              {openedRun}
            </OpenedRow>
          </OpenRow>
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
  /** Its row starts open. With no filter picked it's listed even when the list leaves it out, as for an older run. */
  pinned: PinnedRun | null;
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
          foldFailures: true,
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
  const { entries, openId } = withPinned(listed, pinned, unfiltered);
  const rows = activityRows(entries, name);
  const pinnedRow = openId ? findRun(rows, openId) : null;
  // `undefined` until the reader opens or closes a row; until then the pinned run is the open one.
  const [picks, setPicks] = useState<Opened[] | undefined>(undefined);
  const opened = picks ?? (pinnedRow ? [openedRow(pinnedRow)] : []);
  const openKeys = opened.flatMap((pick) => findOpened(rows, pick) ?? []);
  const toggle = (row: ActivityRow) => {
    const others = opened.filter((pick) => findOpened(rows, pick) !== row.key);
    setPicks(openKeys.includes(row.key) ? others : [...opened, openedRow(row)]);
  };

  const handlers = counts.data?.handlers ?? [];
  const picked = handlers.filter((entry) => handler === null || entry.handler_method === handler);
  const countFor = (value: TimelineShow) => {
    if (value === "restart") return counts.data?.restarts ?? 0;
    const key = value === "near_miss" ? "near_misses" : value;
    return picked.reduce((total, entry) => total + entry[key], 0);
  };
  const showOptions = SHOW_OPTIONS.map((option) => ({
    ...option,
    count: countFor(option.value),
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
        .reduce((total, entry) => total + entry.runs + entry.near_misses, 0),
    })),
  ];
  const routine = new Map<string, number>();
  for (const entry of handlers) {
    if (entry.routine > 0) routine.set(entry.handler_method, (routine.get(entry.handler_method) ?? 0) + entry.routine);
  }
  const losses = timeline.data?.pages[0]?.losses;
  const removedBefore = timeline.data?.pages[0]?.removed_before ?? null;
  const removed = removedBefore === null ? null : removedHistoryText(removedBefore, nowMs);
  const mayBeMissing = hasLosses(losses);
  const nothingRan = mayBeMissing ? "No runs found in this time range." : "Nothing ran in this time range.";
  const found = rows.some((row) => row.kind !== "note") || (show.includes("restart") && rows.length > 0);

  const attributes = watchedAttributes(lines);

  let list: ReactNode;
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
            {unfiltered ? (removed ?? nothingRan) : "Nothing matches in this time range."}
          </NothingMatches>
        )}
        {rowsByDay(rows, nowMs).map(([day, dayRows]) => (
          <section key={day}>
            <DayHeading>{day}</DayHeading>
            <Rows
              rows={dayRows}
              scopeKey={scope.key.join()}
              openKeys={openKeys}
              onToggle={toggle}
              name={name}
              attributes={attributes}
              nowMs={nowMs}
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
        {/* The end of the list, where an older run would be. */}
        {removed && !timeline.hasNextPage && (rows.length > 0 || !unfiltered) && (
          <p className="mt-3 mb-0 text-[15px] text-[var(--look-ink-dim)]" data-testid="activity-removed">
            {removed}
          </p>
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
      {unfiltered && routine.size > 0 && (
        <p className="mt-0 mb-2.5 text-[15px] text-[var(--look-ink-dim)]" data-testid="hidden-runs">
          {[...routine].map(([method, count]) => (
            <span key={method} className="block">
              {count} successful <code>{lastDotSegment(method)}</code> {count === 1 ? "run" : "runs"} hidden.{" "}
              <button
                type="button"
                className={TEXT_LINK_CLASS}
                aria-label={`Show ${lastDotSegment(method)} runs`}
                onClick={() => onFilter({ handler: method })}
              >
                Show
              </button>
            </span>
          ))}
        </p>
      )}
      {mayBeMissing && (
        <p className="mt-0 mb-2.5 text-[15px] text-[var(--look-ink-dim)]" data-testid="activity-losses">
          {losses === null
            ? "Hassette couldn’t check whether any history was lost in this time range, so rows may be missing."
            : "Some history was lost in this time range, for this app or another, so rows may be missing."}{" "}
          <Link href="/diagnostics">See Diagnostics</Link>
        </p>
      )}
      {list}
    </div>
  );
}
