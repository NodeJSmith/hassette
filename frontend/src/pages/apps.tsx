import { keepPreviousData } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link, useSearch } from "wouter";

import { ApiError } from "@/api/client";
import { getAppGrid, getTimelineLosses } from "@/api/endpoints";
import { Dropdown, type DropdownOption } from "@/components/new-look/dropdown";
import { FilterRow, PickedFilter, SearchBox } from "@/components/new-look/filter-row";
import { Headline } from "@/components/new-look/headline";
import { MAIN_PILL_CLASS, NewLookPage, PageTitle, PILL_CLASS } from "@/components/new-look/new-look-page";
import { OutageStrip } from "@/components/new-look/outage-strip";
import { NothingMatches } from "@/components/new-look/panel";
import { UnreadEditsStrip, useUnreadFiles } from "@/components/new-look/unread-edits-strip";
import { ErrorAlert } from "@/components/shared/error-alert";
import { ReloadAllButton } from "@/components/shared/reload-all-button";
import { ReloadChangedButton } from "@/components/shared/reload-changed-button";
import { Spinner } from "@/components/shared/spinner";
import { useDebounced } from "@/hooks/use-debounced";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useEntityNames } from "@/hooks/use-entity-names";
import { useQueryInvalidator } from "@/hooks/use-query-invalidator";
import { useQueryParams } from "@/hooks/use-query-params";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { hasFailedActivityPart, hasLosses } from "@/utils/app-data";
import { parseTargetParam } from "@/utils/app-routes";
import { clockTime, dayName, momentText } from "@/utils/day-time";

import { TargetCallList, targetName } from "./apps-calls";
import { APP_STATES, type AppsSort, type AppState, compareApps, hasState, headlineFor, toAppItem } from "./apps-model";
import { AppsTable, searchText } from "./apps-table";

/** How often the grid re-asks while an enrichment failure is on screen; a healthy grid doesn't poll. */
export const FAILED_PART_RETRY_MS = 30_000;
/** How often the page asks whether history was lost. Nothing announces a run that couldn't be saved. */
const LOSSES_REFETCH_MS = 30_000;
/**
 * How the grid follows finished runs: once they pause, and at least this often while they keep coming. The response
 * carries up to two runs per instance, so it isn't refetched on every run. Status changes don't wait for it: they arrive over
 * the WebSocket.
 */
export const GRID_REFRESH_DEBOUNCE_MS = 2000;
export const GRID_REFRESH_MAX_WAIT_MS = 10_000;

const STATE_TEXT: Record<AppState, string> = { problems: "Problems", running: "Running", stopped: "Stopped" };

const SORT_OPTIONS: readonly DropdownOption<AppsSort>[] = [
  { value: "name", text: "Name" },
  { value: "status", text: "Status" },
];

/** How many apps the headline names before it links to the rest. */
export const NAMED_PROBLEMS = 5;

/** "at 1:59 PM", with the day unless it's today. */
function restartText(ts: number, nowMs: number): string {
  return dayName(ts, nowMs) === "Today" ? `at ${clockTime(ts)}` : momentText(ts, nowMs);
}

const PROBLEM_LINK_CLASS =
  "relative cursor-pointer border-0 bg-transparent p-0 font-semibold text-[var(--look-head-ink)] underline decoration-[var(--look-bad)]/50 underline-offset-[3px]";

export function AppsPage() {
  useDocumentTitle("Apps");

  const appStatus = useAppStore((s) => s.appStatus);
  const restartEpochSeconds = useAppStore((s) => s.restartEpochSeconds);
  // Re-renders as time passes, so "Today" turns into "Yesterday" on a page left open.
  useAppStore((s) => s.tick);
  const executionCompleted = useAppStore((s) => s.executionCompleted);
  const {
    data,
    error: gridError,
    isPending: gridLoading,
  } = useScopedQuery(queryKeys.appGrid(), (since, signal) => getAppGrid(since, signal), {
    // The apps list must render even when HA/WS is unreachable (design/specs/018-dashboard-without-ha) —
    // don't block on the restart epoch like other scoped views. Falls back to an all-time window until
    // it arrives, then refetches with the accurate restart-relative window.
    waitForRestartEpoch: false,
    // Keep the list populated during that refetch instead of dropping to the full-page spinner.
    placeholderData: keepPreviousData,
    // Otherwise the grid only refetches on execution events, so a part that failed could stay missing on a quiet
    // system indefinitely.
    refetchInterval: (query) => (hasFailedActivityPart(query.state.data) ? FAILED_PART_RETRY_MS : false),
  });

  // Its own request, since the grid isn't refetched while runs aren't being saved.
  const lossesQuery = useScopedQuery(queryKeys.timelineLosses(), (since, signal) => getTimelineLosses(since, signal), {
    waitForRestartEpoch: false,
    placeholderData: keepPreviousData,
    refetchInterval: LOSSES_REFETCH_MS,
  });
  // A retry of a check that never answered is "pending" again, but the last word on it is still that it failed.
  const lossesUnread = lossesQuery.isError || (lossesQuery.data === undefined && lossesQuery.errorUpdatedAt > 0);
  const losses = lossesUnread ? null : lossesQuery.data;

  useQueryInvalidator(
    executionCompleted,
    (events) => events !== null,
    queryKeys.appGrid(),
    GRID_REFRESH_DEBOUNCE_MS,
    GRID_REFRESH_MAX_WAIT_MS,
  );

  const unread = useUnreadFiles().length > 0;
  const name = useEntityNames();
  const qp = useQueryParams();
  const state = APP_STATES.find((candidate) => candidate === qp.get("status")) ?? null;
  const sort: AppsSort = qp.get("sort") === "status" ? "status" : "name";
  const search = qp.get("search") ?? "";
  const callSearch = useDebounced(search.trim());
  const target = parseTargetParam(qp.get("target"));

  const urlQuery = useSearch();
  const setAppsQuery = useAppStore((s) => s.setAppsQuery);
  useEffect(() => setAppsQuery(urlQuery), [urlQuery, setAppsQuery]);

  if (gridLoading) return <Spinner />;

  const unavailable = gridError instanceof ApiError && gridError.status === 503;
  const errorText = unavailable ? "Telemetry unavailable — the database is unreachable." : gridError?.message;
  if (gridError && !data) return <ErrorAlert data-testid="apps-load-error">{errorText}</ErrorAlert>;

  const nowMs = Date.now();
  const items = (data?.apps ?? []).map((entry) => toAppItem(entry, appStatus));
  const headline = headlineFor(items, losses);
  const mayBeMissing = hasLosses(losses);
  const restarted = restartEpochSeconds !== null && `Last restart ${restartText(restartEpochSeconds, nowMs)}.`;
  const detail = (
    <>
      {headline.detail}
      {mayBeMissing && (
        <>
          {" "}
          <Link href="/diagnostics">See Diagnostics</Link>.
        </>
      )}
      {restarted && ` ${restarted}`}
    </>
  );

  const query = search.trim().toLowerCase();
  const found = items.filter((item) => !query || searchText(item, name).includes(query));
  const listed = found.filter((item) => state === null || hasState(item, state)).sort(compareApps(sort));
  const stateOptions: DropdownOption<AppState | "all">[] = [
    { value: "all", text: "All", count: found.length },
    ...APP_STATES.map((value) => ({
      value,
      text: STATE_TEXT[value],
      count: found.filter((item) => hasState(item, value)).length,
    })),
  ];
  const unnamed = headline.problems.length - NAMED_PROBLEMS;
  const callList = {
    appNames: new Map(items.map((item) => [item.appKey, item.name])),
    name,
    nowMs,
    refresh: { debounceMs: GRID_REFRESH_DEBOUNCE_MS, maxWaitMs: GRID_REFRESH_MAX_WAIT_MS },
  };

  return (
    <NewLookPage testId="apps-page">
      <PageTitle title="Apps">
        {/* The strip has its own while it shows. */}
        {!unread && <ReloadChangedButton className={MAIN_PILL_CLASS} />}
        <ReloadAllButton className={PILL_CLASS} />
      </PageTitle>
      {gridError && (
        <div className="mb-3">
          <ErrorAlert data-testid="apps-refresh-error">Couldn’t refresh the apps. {errorText}</ErrorAlert>
        </div>
      )}
      <Headline tone={headline.tone} title={headline.title} detail={detail}>
        {headline.problems.length > 0 && (
          <ul className="mt-3 mb-0 grid list-none gap-1 p-0 text-[17px]" data-testid="apps-problems">
            {headline.problems.slice(0, NAMED_PROBLEMS).map((problem) => (
              <li key={problem.appKey}>
                <Link href={problem.href} className={PROBLEM_LINK_CLASS}>
                  {problem.name}
                </Link>{" "}
                <span className="text-[var(--look-ink-detail)]">{problem.what}</span>
              </li>
            ))}
            {unnamed > 0 && (
              <li>
                <button
                  type="button"
                  className={PROBLEM_LINK_CLASS}
                  onClick={() => qp.set({ status: "problems", search: null, target: null })}
                >
                  Show {unnamed} more
                </button>
              </li>
            )}
          </ul>
        )}
      </Headline>
      <UnreadEditsStrip />
      <OutageStrip nowMs={nowMs} />
      {items.length > 0 && (
        <>
          <FilterRow>
            {target ? (
              <PickedFilter
                kind={target.kind}
                value={targetName(target, name)}
                onClear={() => qp.set({ target: null })}
              />
            ) : (
              <>
                <Dropdown
                  label="Status"
                  options={stateOptions}
                  value={state ?? "all"}
                  defaultValue="all"
                  onChange={(value) => qp.set({ status: value === "all" ? null : value })}
                  testId="apps-status"
                />
                <Dropdown
                  label="Sort"
                  options={SORT_OPTIONS}
                  value={sort}
                  defaultValue="name"
                  onChange={(value) => qp.set({ sort: value === "name" ? null : value })}
                  testId="apps-sort"
                />
              </>
            )}
            <SearchBox
              value={search}
              onChange={(value) => qp.set({ search: value || null, target: null })}
              placeholder="Search apps or entities"
              label="Search apps, activity and entities"
              testId="apps-search"
            />
          </FilterRow>
          {target ? (
            <TargetCallList key={`${target.kind}:${target.id}`} wanted={{ target }} {...callList} />
          ) : (
            <>
              <div data-testid="apps-list">
                {listed.length > 0 ? (
                  <AppsTable items={listed} state={state} name={name} nowMs={nowMs} mayBeMissing={mayBeMissing} />
                ) : (
                  <NothingMatches>{query ? `No app matches “${search}”.` : "No apps match"}</NothingMatches>
                )}
              </div>
              {callSearch && (
                <TargetCallList
                  wanted={{ search: callSearch }}
                  hideEmpty={found.length > 0 || callSearch !== search.trim()}
                  {...callList}
                />
              )}
            </>
          )}
        </>
      )}
    </NewLookPage>
  );
}
