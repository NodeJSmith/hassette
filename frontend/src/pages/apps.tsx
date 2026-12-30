import { keepPreviousData } from "@tanstack/react-query";

import { ApiError } from "@/api/client";
import { getAppGrid } from "@/api/endpoints";
import { FailedAppsAlert } from "@/components/layout/failed-apps-alert";
import { Dropdown, type DropdownOption } from "@/components/new-look/dropdown";
import { FilterRow, SearchBox } from "@/components/new-look/filter-row";
import { Headline } from "@/components/new-look/headline";
import {
  DayHeading,
  MAIN_PILL_CLASS,
  NewLookPage,
  PageTitle,
  PILL_CLASS,
  SectionHeading,
} from "@/components/new-look/new-look-page";
import { NothingMatches, Panel } from "@/components/new-look/panel";
import { ErrorAlert } from "@/components/shared/error-alert";
import { ReloadAllButton } from "@/components/shared/reload-all-button";
import { ReloadChangedButton } from "@/components/shared/reload-changed-button";
import { Spinner } from "@/components/shared/spinner";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useEntityNames } from "@/hooks/use-entity-names";
import { useQueryInvalidator } from "@/hooks/use-query-invalidator";
import { useQueryParams } from "@/hooks/use-query-params";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { type TimePreset, useAppStore } from "@/state/store";
import { hasFailedActivityPart } from "@/utils/app-data";

import { DeviceCallList } from "./apps-calls";
import {
  type AppItem,
  type AppsView,
  compareNewest,
  compareProblems,
  GROUP_ORDER,
  groupOf,
  headlineFor,
  toAppItem,
} from "./apps-model";
import { AppRow, searchText } from "./apps-row";

/** How often the grid re-asks while an enrichment failure is on screen; a healthy grid doesn't poll. */
export const FAILED_PART_RETRY_MS = 30_000;
/**
 * How the grid follows finished runs: once they pause, and at least this often while they keep coming. The response
 * carries two runs per app, so it isn't refetched on every run. Status changes don't wait for it: they arrive over
 * the WebSocket.
 */
export const GRID_REFRESH_DEBOUNCE_MS = 2000;
export const GRID_REFRESH_MAX_WAIT_MS = 10_000;

/** What the headline's failures and refused calls cover, for each time range. */
const RANGE_TEXT: Record<TimePreset, string> = {
  "since-restart": "since the last restart",
  "1h": "in the last hour",
  "24h": "in the last 24 hours",
  "7d": "in the last 7 days",
};

const VIEW_OPTIONS: readonly DropdownOption<AppsView>[] = [
  { value: "action", text: "Last action" },
  { value: "recent", text: "Most recent" },
];

type AppsOrder = "newest" | "name";

const ORDER_OPTIONS: readonly DropdownOption<AppsOrder>[] = [
  { value: "newest", text: "Newest first" },
  { value: "name", text: "A to Z" },
];

export function AppsPage() {
  useDocumentTitle("Apps");

  const appStatus = useAppStore((s) => s.appStatus);
  const timePreset = useAppStore((s) => s.timePreset);
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  const preset = urlWindowParam ?? timePreset;
  // Re-renders as time passes, so "Today" turns into "Yesterday" on a page left open.
  useAppStore((s) => s.tick);
  const executionCompleted = useAppStore((s) => s.executionCompleted);
  const {
    data,
    error: gridError,
    isPending: gridLoading,
  } = useScopedQuery(
    queryKeys.appGrid(),
    // The preset travels with the response, so rows kept on screen while a new range loads keep their own words.
    async (since, signal) => ({ grid: await getAppGrid(since, signal), preset }),
    {
      // The apps list must render even when HA/WS is unreachable (design/specs/018-dashboard-without-ha) —
      // don't block on the restart epoch like other scoped views. Falls back to an all-time window until
      // it arrives, then refetches with the accurate restart-relative window.
      waitForRestartEpoch: false,
      // Keep the list populated during that refetch instead of dropping to the full-page spinner.
      placeholderData: keepPreviousData,
      // Otherwise the grid only refetches on execution events, so a part that failed could stay missing on a quiet
      // system indefinitely.
      refetchInterval: (query) => (hasFailedActivityPart(query.state.data?.grid) ? FAILED_PART_RETRY_MS : false),
    },
  );

  useQueryInvalidator(
    executionCompleted,
    (events) => events !== null,
    queryKeys.appGrid(),
    GRID_REFRESH_DEBOUNCE_MS,
    GRID_REFRESH_MAX_WAIT_MS,
  );

  const name = useEntityNames();
  const qp = useQueryParams();
  const view: AppsView = qp.get("run") === "recent" ? "recent" : "action";
  const order: AppsOrder = qp.get("sort") === "name" ? "name" : "newest";
  const search = qp.get("search") ?? "";

  if (gridLoading) return <Spinner />;

  if (gridError) {
    const isUnavailable = gridError instanceof ApiError && gridError.status === 503;
    return (
      <>
        {/* Which apps failed to start doesn't come from telemetry, so it can still be said. */}
        <FailedAppsAlert />
        <ErrorAlert data-testid="apps-load-error">
          {isUnavailable ? "Telemetry unavailable — the database is unreachable." : gridError.message}
        </ErrorAlert>
      </>
    );
  }

  const nowMs = Date.now();
  const items = (data?.grid.apps ?? []).map((entry) => toAppItem(entry, appStatus));
  const since = data?.grid.since;
  const range = since === null || since === undefined ? "in the recorded history" : RANGE_TEXT[data?.preset ?? preset];
  const headline = headlineFor(items, range);
  const problems = items.filter((item) => item.problem).sort(compareProblems);

  const query = search.trim().toLowerCase();
  // Whether the list below leaves out the apps already shown above it.
  const restOnly = order === "newest" && !query && problems.length > 0 && problems.length < items.length;
  const matches = (item: AppItem) => !query || searchText(item, view, name).includes(query);
  const row = (item: AppItem, grouped: boolean) => (
    <AppRow key={item.appKey} item={item} view={view} name={name} nowMs={nowMs} grouped={grouped} />
  );

  function appList() {
    const nothing = <NothingMatches>No app matches “{search}”.</NothingMatches>;
    if (order === "name") {
      const found = items.filter(matches).sort((a, b) => a.name.localeCompare(b.name));
      if (found.length === 0) return query ? nothing : null;
      return <Panel>{found.map((item) => row(item, false))}</Panel>;
    }
    // A search covers every app, so the ones that need a look are listed again, under their own heading.
    const listed = items.filter((item) => (query || !item.problem) && matches(item));
    if (listed.length === 0) return query ? nothing : null;
    return GROUP_ORDER.map((group) => {
      const inGroup = listed
        .filter((item) => groupOf(item, view, nowMs) === group)
        .sort(group === "Needs a look" ? compareProblems : (a, b) => compareNewest(a, b, view));
      if (inGroup.length === 0) return null;
      return (
        <section key={group}>
          <DayHeading>{group}</DayHeading>
          <Panel>{inGroup.map((item) => row(item, true))}</Panel>
        </section>
      );
    });
  }

  return (
    <NewLookPage testId="apps-page">
      <PageTitle title="Apps">
        <ReloadChangedButton className={MAIN_PILL_CLASS} />
        <ReloadAllButton className={PILL_CLASS} />
      </PageTitle>
      <Headline tone={headline.tone} title={headline.title} detail={headline.detail} />
      {problems.length > 0 && <Panel testId="apps-problems">{problems.map((item) => row(item, true))}</Panel>}
      {items.length > 0 && (
        <>
          <SectionHeading>{restOnly ? "Everything else" : "All apps"}</SectionHeading>
          <FilterRow>
            <Dropdown
              label="Run"
              options={VIEW_OPTIONS}
              value={view}
              defaultValue="action"
              onChange={(value) => qp.set({ run: value === "action" ? null : value })}
              testId="apps-run"
            />
            <Dropdown
              label="Sort"
              options={ORDER_OPTIONS}
              value={order}
              defaultValue="newest"
              onChange={(value) => qp.set({ sort: value === "newest" ? null : value })}
              testId="apps-sort"
            />
            <SearchBox
              value={search}
              onChange={(value) => qp.set({ search: value || null })}
              placeholder="Search apps or devices"
              label="Search apps, activity and devices"
              testId="apps-search"
            />
          </FilterRow>
          <div data-testid="apps-list">{appList()}</div>
          {query && (
            <DeviceCallList
              search={search.trim()}
              appNames={new Map(items.map((item) => [item.appKey, item.name]))}
              name={name}
              nowMs={nowMs}
              refresh={{ debounceMs: GRID_REFRESH_DEBOUNCE_MS, maxWaitMs: GRID_REFRESH_MAX_WAIT_MS }}
            />
          )}
        </>
      )}
    </NewLookPage>
  );
}
