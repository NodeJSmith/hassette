import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { ApiError } from "@/api/client";
import { getExecutionDetail, type LogCountGroup, type LogEntry } from "@/api/endpoints";
import { DayHeading } from "@/components/new-look/new-look-page";
import { NotListed, type NotListedItem } from "@/components/new-look/not-listed";
import { NothingMatches, Panel } from "@/components/new-look/panel";
import { ErrorAlert } from "@/components/shared/error-alert";
import { Spinner } from "@/components/shared/spinner";
import { useManifests } from "@/hooks/use-manifests";
import { useQueryParams } from "@/hooks/use-query-params";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/state/store";
import { pluralize } from "@/utils/format";
import { ALL_TIME_TEXT, RANGE_TEXT } from "@/utils/time-window";
import { toggled } from "@/utils/toggle";

import { LogFilterBar } from "./log-filters";
import { LatestHeadline, MomentHeadline, type MomentSubject } from "./log-headline";
import { LINE_INDENT_CLASS, LogRow } from "./log-row";
import {
  functionRole,
  HASSETTE_APP,
  isAsked,
  LEVEL_KEYS,
  type LogFilters,
  logHeadline,
  type LogScope,
  logSections,
  type LogSort,
  sumCounts,
} from "./logs-model";
import { useLogData } from "./use-log-data";

/** How far either side of its moment "Logs around this time" reaches, and how much each widening adds. */
export const AROUND_SECONDS = 300;

/** How far below the screen the end of the list can be when the next page starts loading. */
const LOAD_AHEAD = "0px 0px 800px 0px";
const SORTS: readonly LogSort[] = ["newest", "oldest", "level", "app", "handler"];
const EDGE_CLASS = cn(
  "block min-h-11 w-full cursor-pointer border-0 bg-transparent py-1.5 pe-2 text-start text-[var(--look-accent)] hover:bg-[var(--look-hover)]",
  LINE_INDENT_CLASS,
);

function numberParam(value: string | null): number | null {
  const number = Number(value);
  return value !== null && Number.isFinite(number) ? number : null;
}

/** The URL's filters and sort, ignoring values the page doesn't offer. */
function useLogParams(scopedApp: string | undefined) {
  const qp = useQueryParams();
  const listed = (qp.get("level") ?? "").toLowerCase().split(",");
  const filters: LogFilters = {
    app: scopedApp ? "" : (qp.get("app") ?? ""),
    handler: qp.get("handler") ?? "",
    levels: LEVEL_KEYS.filter((level) => listed.includes(level)),
    search: qp.get("search") ?? "",
  };
  const picked = SORTS.find((sort) => sort === qp.get("sort")) ?? "newest";
  const oneApp = Boolean(scopedApp || (filters.app && filters.app !== HASSETTE_APP));
  // "By app" and "by handler" are one choice, named for what's left to tell the lines apart by.
  const sort: LogSort = picked === "app" || picked === "handler" ? (oneApp ? "handler" : "app") : picked;

  return {
    qp,
    filters,
    sort,
    oneApp,
    change({ levels, ...changes }: Partial<LogFilters>) {
      qp.set({ ...changes, ...(levels && { level: levels.join(",") }) });
    },
    setSort: (next: LogSort) => qp.set({ sort: next === "newest" ? null : next }),
  };
}

function useApps() {
  const { data: manifests = [] } = useManifests();
  const names = new Map(manifests.map((manifest) => [manifest.app_key, manifest.display_name ?? manifest.app_key]));
  const several = new Set(manifests.filter((manifest) => manifest.instance_count > 1).map((m) => m.app_key));
  return {
    appName: (appKey: string | null) => (appKey ? (names.get(appKey) ?? appKey) : "Hassette"),
    /** The instance a line is from, when its app has more than one to tell apart. */
    instanceOf: (entry: LogEntry) =>
      entry.app_key && several.has(entry.app_key) ? (entry.instance_name ?? null) : null,
  };
}

interface LogViewProps {
  /** Set on an app's Logs tab, which has no App dropdown and no "Logs around" view of its own. */
  appKey?: string;
  instanceName?: string;
}

/**
 * The log list with its headline and filters: the Logs page, and an app's Logs tab. With `at` or `execution_id` in
 * the address, the Logs page shows the moment they name.
 */
export function LogView({ appKey, instanceName }: LogViewProps) {
  const qp = useQueryParams();
  const atParam = numberParam(qp.get("at"));
  const executionId = appKey ? null : qp.get("execution_id");
  if (appKey || (atParam === null && executionId === null)) {
    return <LogList scope={{ appKey, instanceName }} moment={null} />;
  }
  // Keyed so that going to another moment starts again from five minutes either side.
  return <MomentLoader key={`${atParam}:${executionId}`} at={atParam} executionId={executionId} />;
}

interface Moment {
  at: number;
  lineId: number | null;
  executionId: string | null;
  /** The run's own lines, however the list is filtered. */
  runLines: LogEntry[] | null;
  from: string | null;
}

/** Works out what moment the address names. A run alone says when it started. */
function MomentLoader({ at, executionId }: { at: number | null; executionId: string | null }) {
  const qp = useQueryParams();
  const run = useQuery({
    queryKey: queryKeys.executionDetail(executionId ?? "", "all"),
    queryFn: ({ signal }) => getExecutionDetail(executionId!, signal, "all"),
    enabled: executionId !== null,
  });
  if (executionId !== null && run.isPending) return <Spinner />;

  const moment = at ?? run.data?.execution?.execution_start_ts ?? run.data?.logs[0]?.timestamp;
  if (moment === undefined) {
    return (
      <>
        {run.error ? (
          <ErrorAlert>{run.error.message}</ErrorAlert>
        ) : (
          <NothingMatches>That run isn’t in the recorded history any more.</NothingMatches>
        )}
      </>
    );
  }
  const from = qp.get("from");
  return (
    <LogList
      scope={{ everything: true }}
      moment={{
        at: moment,
        executionId,
        lineId: numberParam(qp.get("line_id")),
        // Unknown, not none, when the run couldn't be read.
        runLines: run.data?.logs ?? null,
        // Only a path in this app: the address can be written by anyone.
        from: from?.startsWith("/apps/") ? from : null,
      }}
    />
  );
}

function momentSubject(
  moment: Moment,
  entries: readonly LogEntry[],
  { appName, instanceOf }: ReturnType<typeof useApps>,
) {
  const [first] = moment.runLines ?? [];
  const fn = first?.handler ? functionRole(first) : null;
  const line = entries.find((entry) => entry.id === moment.lineId);
  const subject: MomentSubject = {
    run: fn ? { ...fn, appName: appName(first.app_key ?? null), instance: instanceOf(first) } : null,
    runLineCount: moment.runLines?.length,
    line: moment.lineId === null ? undefined : { appName: line ? appName(line.app_key ?? null) : null },
  };
  return subject;
}

/** What the default view leaves out, each count a way to list it. */
function leftOut(
  counts: readonly LogCountGroup[],
  app: string | undefined,
  change: (changes: Partial<LogFilters>) => void,
): NotListedItem[] {
  const groups = counts.filter((group) => !app || group.app_key === app);
  const own = sumCounts(groups.filter((group) => group.author === "framework" && group.level === "INFO"));
  const debug = sumCounts(groups.filter((group) => group.level === "DEBUG"));
  const items: NotListedItem[] = [];
  if (own) {
    items.push({
      key: "hassette",
      text: `${pluralize(own, "info line")} from Hassette itself`,
      // Under one app, "Hassette" isn't a choice, so this lists the info lines, the app's own among them.
      onSelect: () => change(app ? { levels: ["info"] } : { app: HASSETTE_APP, handler: "", levels: ["info"] }),
    });
  }
  if (debug) {
    items.push({ key: "debug", text: pluralize(debug, "debug line"), onSelect: () => change({ levels: ["debug"] }) });
  }
  return items;
}

function LogList({ scope, moment }: { scope: LogScope; moment: Moment | null }) {
  const { filters, sort, oneApp, change, setSort } = useLogParams(scope.appKey);
  const { appName, instanceOf } = useApps();
  const [openIds, setOpenIds] = useState<number[]>([]);
  const [wider, setWider] = useState({ earlier: 0, later: 0 });
  // Re-renders as time passes, so "Today" turns into "Yesterday" on a page left open.
  useAppStore((s) => s.tick);
  const nowMs = Date.now();

  const stretch = moment && {
    since: moment.at - AROUND_SECONDS * (1 + wider.earlier),
    until: moment.at + AROUND_SECONDS * (1 + wider.later),
  };
  const data = useLogData({ filters, sort, scope, window: stretch, openIds });
  const { list, entries, counts, totals } = data;

  const isMarked = (entry: LogEntry) =>
    moment !== null &&
    (entry.id === moment.lineId || (moment.executionId !== null && entry.execution_id === moment.executionId));
  const filtered = Boolean(filters.app || filters.handler || filters.levels.length || filters.search);
  // A busy stretch is longer than a page, so read on until the line the view was opened for is on screen.
  const seeking =
    !filtered &&
    moment !== null &&
    (moment.lineId !== null || Boolean(moment.runLines?.length)) &&
    !entries.some(isMarked);
  const { hasNextPage, isFetching, isError, fetchNextPage } = list;
  useEffect(() => {
    if (seeking && hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [seeking, hasNextPage, isFetching, isError, fetchNextPage]);

  if (data.handlerError && !list.data) return <LoadError error={data.handlerError} />;
  if (list.isPending) return <Spinner />;
  // Nothing was ever read. A later failure leaves the lines on screen, with the error above them.
  if (!list.data) return <LoadError error={list.error} />;

  const range = data.since === null ? ALL_TIME_TEXT : RANGE_TEXT[data.preset];
  const asked = isAsked(filters, scope);
  const byFunction = oneApp || sort === "app" || sort === "handler";
  const withDay = sort !== "newest" && sort !== "oldest";
  const error = list.error ?? data.handlerError ?? data.countsError;

  const rows = (lines: readonly LogEntry[]) =>
    lines.map((entry) => (
      <LogRow
        key={entry.id}
        entry={entry}
        appName={appName(entry.app_key ?? null)}
        // Under one app, or on a line being looked for, which instance isn't said anywhere else.
        instance={!scope.instanceName && (oneApp || isMarked(entry)) ? instanceOf(entry) : null}
        byFunction={byFunction}
        withDay={withDay}
        marked={isMarked(entry)}
        open={openIds.includes(entry.id)}
        onToggle={() => setOpenIds((open) => toggled(open, entry.id))}
        nowMs={nowMs}
      />
    ));

  function showNewLines() {
    // Sorted any other way, a long list's new lines can be on a page that isn't loaded.
    if (sort !== "newest" && list.hasNextPage) setSort("newest");
    data.showNew();
  }
  const showNew = data.fresh > 0 && (
    <button type="button" className={EDGE_CLASS} onClick={showNewLines} data-testid="logs-new">
      Show {pluralize(data.fresh, "new line")}
    </button>
  );
  const more = list.hasNextPage && (
    <MoreLines
      // A page that arrives, or another list, starts over.
      key={JSON.stringify([data.listKey, list.data.pages.length])}
      failed={list.isFetchNextPageError}
      busy={isFetching}
      onLoad={() => void fetchNextPage()}
    />
  );
  const widen = (side: "earlier" | "later") => (
    <button type="button" className={EDGE_CLASS} onClick={() => setWider((now) => ({ ...now, [side]: now[side] + 1 }))}>
      Show {AROUND_SECONDS / 60} more minutes {side === "later" ? "after" : "before"}
    </button>
  );
  // The link for later lines sits at whichever end of the list is the later one.
  const [top, bottom] = !moment
    ? [null, null]
    : sort === "newest"
      ? [widen("later"), widen("earlier")]
      : sort === "oldest"
        ? [widen("earlier"), widen("later")]
        : [
            null,
            <>
              {widen("later")}
              {widen("earlier")}
            </>,
          ];

  const sections = logSections(entries, sort, nowMs, appName);
  const nothing = filters.search
    ? `No line matches “${filters.search}”.`
    : filtered
      ? "No lines match."
      : `Nothing was logged ${moment ? "around then" : range}.`;
  // With the newest at the top, that's where new lines belong; otherwise they get a panel of their own.
  const newInList = sort === "newest" && sections.length > 0;

  return (
    <div data-testid="log-view">
      {moment ? (
        <MomentHeadline
          at={moment.at}
          subject={momentSubject(moment, entries, { appName, instanceOf })}
          from={moment.from}
          nowMs={nowMs}
        />
      ) : (
        totals && (
          <LatestHeadline
            headline={logHeadline(totals, range, nowMs, scope.appKey ? undefined : appName)}
            // What the headline counts is every app's, so the other filters come off.
            onShow={(level) => change({ app: "", handler: "", levels: [level], search: "" })}
          />
        )
      )}
      {error && <LoadError error={error} />}
      <LogFilterBar
        filters={filters}
        sort={sort}
        scope={scope}
        counts={counts}
        appName={appName}
        onChange={change}
        onSort={setSort}
      />
      {!asked && counts && <NotListed items={leftOut(counts, scope.appKey ?? (filters.app || undefined), change)} />}
      {showNew && !newInList && <Panel>{showNew}</Panel>}
      {sections.length === 0 ? (
        <>
          <NothingMatches>{nothing}</NothingMatches>
          {moment && (
            <Panel>
              {widen("later")}
              {widen("earlier")}
            </Panel>
          )}
        </>
      ) : (
        sections.map((section, index) => (
          <section key={`${section.heading}:${index}`}>
            <DayHeading>{section.heading}</DayHeading>
            <Panel testId="log-section">
              {index === 0 && (
                <>
                  {newInList && showNew}
                  {top}
                </>
              )}
              {rows(section.entries)}
              {index === sections.length - 1 && (
                <>
                  {more}
                  {bottom}
                </>
              )}
            </Panel>
          </section>
        ))
      )}
    </div>
  );
}

interface MoreLinesProps {
  /** The last try failed. The end of the list then offers another. */
  failed: boolean;
  /** The list is being read already, for more lines or for new ones. */
  busy: boolean;
  onLoad: () => void;
}

/** The end of a list with more to load. It loads as it comes near the screen. */
function MoreLines({ failed, busy, onLoad }: MoreLinesProps) {
  const end = useRef<HTMLDivElement>(null);
  // Remembered, because reading the list again for new lines clears `failed`, and a failing page would be tried again
  // each time.
  const [waiting, setWaiting] = useState(false);
  if (failed && !waiting) setWaiting(true);
  const load = useRef(onLoad);
  useEffect(() => {
    load.current = onLoad;
  });
  // A new observer reports straight away, so making one after each load goes on loading while the end is still near.
  useEffect(() => {
    if (busy || waiting || !end.current) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) load.current();
      },
      { rootMargin: LOAD_AHEAD },
    );
    observer.observe(end.current);
    return () => observer.disconnect();
  }, [busy, waiting]);

  if (waiting) {
    return (
      <button type="button" className={EDGE_CLASS} onClick={onLoad} disabled={busy} data-testid="logs-more-retry">
        Couldn’t load more lines. Try again
      </button>
    );
  }
  return (
    <div ref={end} className={cn("py-2.5 text-[var(--look-ink-dim)]", LINE_INDENT_CLASS)} data-testid="logs-more">
      Loading more lines
    </div>
  );
}

function LoadError({ error }: { error: Error }) {
  const unavailable = error instanceof ApiError && error.status === 503;
  return (
    <ErrorAlert data-testid="logs-load-error">
      {unavailable ? "Couldn’t read the logs: the database is unreachable." : error.message}
    </ErrorAlert>
  );
}
