import { keepPreviousData } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError } from "@/api/client";
import { getAppGrid } from "@/api/endpoints";
import { EmptyState } from "@/components/shared/empty-state";
import { ErrorAlert } from "@/components/shared/error-alert";
import { ReloadAllButton } from "@/components/shared/reload-all-button";
import { ReloadChangedButton } from "@/components/shared/reload-changed-button";
import { ARIA_SORT_FOR_DIRECTION, SortHeader } from "@/components/shared/sort-header";
import { Spinner } from "@/components/shared/spinner";
import { StatsStrip, type StatsStripCell } from "@/components/shared/stats-strip";
import { StatusShape } from "@/components/shared/status-shape";
import { TableCard } from "@/components/shared/table-card";
import { TableFooter } from "@/components/shared/table-footer";
import type { ColumnFilters } from "@/components/shared/table-types";
import { Button } from "@/components/ui/button";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { BREAKPOINT_SIDEBAR, useMediaQuery } from "@/hooks/use-media-query";
import { useQueryInvalidator } from "@/hooks/use-query-invalidator";
import { useQueryParams } from "@/hooks/use-query-params";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { useUptimeSeconds } from "@/hooks/use-uptime-seconds";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { type LiveAppStatus, useAppStore } from "@/state/store";
import {
  appLiveStatus,
  type AppRow,
  type AppSortState,
  compareAppRows,
  hasFailedActivityPart,
  sumOrNull,
  toAppRow,
  totalRuns,
} from "@/utils/app-data";
import { EMPTY_PLACEHOLDER, pluralize } from "@/utils/format";
import type { StatusKind } from "@/utils/status";
import { PRESET_WINDOW_SECONDS } from "@/utils/time-window";

import { AppTableRow } from "./apps-table-row";

const FILTER_OPTIONS = ["all", "running", "failed", "degraded", "stopped", "disabled", "blocked"] as const;
type FilterId = (typeof FILTER_OPTIONS)[number];

const FILTER_TONES: Record<FilterId, StatusKind | null> = {
  all: null,
  running: "ok",
  failed: "err",
  degraded: "warn",
  stopped: "mute",
  disabled: "mute",
  blocked: "warn",
};

const MIN_WINDOW_FOR_RATE_CALC = 60;
/** How often the grid re-asks while an enrichment failure is on screen; a healthy grid doesn't poll. */
export const FAILED_PART_RETRY_MS = 30_000;
const SECONDS_PER_HOUR = 3600;
const VALID_SORT_KEYS: ReadonlySet<string> = new Set<AppSortState["key"]>(["name", "status", "error", "runs", "last"]);

/** StatusShape size (px) for the status-filter menu rows, sized to sit inline with their
 * text-xs labels. Smaller than the shared STATUS_SHAPE_SIZE (10px), which is sized for the
 * list rows and detail panes that import it — this page's table does not use it. */
const FILTER_SHAPE_SIZE = 8;

/** Stats-strip grid columns below the sidebar breakpoint. Mirrors StatsStrip's own
 * `max-sidebar:grid-cols-4` so the two agree regardless of CSS rule ordering; above the
 * breakpoint we pass no override and StatsStrip's default column count applies. */
const COMPACT_STATS_COLUMNS = 4;

/** `<colgroup>` widths as a percent of table width, index-aligned with the `<th>` cells below.
 * The compact layout drops the last-error, runs, last-fired, and actions columns, so app and
 * status absorb their width. Both lists total 100%. */
const COLUMN_WIDTHS: Record<"compact" | "full", readonly { column: string; width: string }[]> = {
  compact: [
    { column: "app", width: "72%" },
    { column: "status", width: "28%" },
  ],
  full: [
    { column: "app", width: "35%" },
    { column: "status", width: "12%" },
    { column: "error", width: "22%" },
    { column: "runs", width: "10%" },
    { column: "last", width: "11%" },
    { column: "actions", width: "10%" },
  ],
};

const PAGE_CLASS = "flex min-h-0 flex-1 flex-col gap-8 p-8 max-mobile:p-3 max-small-mobile:p-2";
const PAGE_HEADER_CLASS = "flex items-baseline gap-4 border-b border-border pb-3";
const PAGE_TITLE_CLASS =
  "m-0 font-[family-name:var(--font-heading)] text-[length:var(--text-display)] font-normal tracking-[var(--text-display-tracking)] text-foreground";
const TABLE_SECTION_CLASS = "flex flex-col gap-3";
const SEARCH_INPUT_CLASS =
  "min-w-[var(--size-search-min)] self-end rounded-md border border-[var(--border-strong)] bg-input px-2 py-1.5 font-sans text-[length:var(--text-mono-sm)] text-foreground outline-none placeholder:text-foreground-faint focus-visible:border-primary focus-visible:shadow-[0_0_0_2px_var(--primary-soft)] max-mobile:w-full max-mobile:min-w-0 max-mobile:self-stretch";
// This page hand-rolls its <table>, so cell styling rides on the table element as `[&_th]`/
// `[&_td]` child selectors. Split by what each group styles, then joined verbatim (not via cn(),
// which would reorder and merge the groups).
const TABLE_FRAME_CLASS = "w-full table-fixed border-collapse bg-card";
const TABLE_HEAD_CELL_CLASS =
  "[&_thead_tr]:bg-muted [&_th]:border-b [&_th]:border-border [&_th]:px-3 [&_th]:py-2 [&_th]:text-left [&_th]:font-mono [&_th]:text-xs [&_th]:font-medium [&_th]:uppercase [&_th]:text-muted-foreground [&_th]:whitespace-nowrap";
const TABLE_BODY_CELL_CLASS =
  "[&_td]:border-b [&_td]:border-border [&_td]:px-3 [&_td]:py-2 [&_td]:align-middle [&_td]:text-[length:var(--text-small)] [&_td]:overflow-hidden [&_td]:text-ellipsis";
const TABLE_ROW_CLASS = "[&_tbody_tr:last-child_td]:border-b-0 [&_tbody_tr:hover]:bg-muted";
const DATA_TABLE_CLASS = [TABLE_FRAME_CLASS, TABLE_HEAD_CELL_CLASS, TABLE_BODY_CELL_CLASS, TABLE_ROW_CLASS].join(" ");

/** True when a raw `?filter=` query param names one of the FILTER_OPTIONS. Narrows to FilterId so
 * callers need no cast. */
function isFilterId(value: string | null): value is FilterId {
  return value !== null && FILTER_OPTIONS.some((option) => option === value);
}

function buildAppsCells(
  apps: AppRow[],
  appStatuses: LiveAppStatus,
  windowSeconds: number | null,
  isMobile: boolean,
): StatsStripCell[] {
  // Derived from FILTER_OPTIONS (minus "all") so the counted status set can't drift from the
  // filter list — a status added to one is automatically counted by the other.
  const statusCounts: Record<string, number> = Object.fromEntries(
    FILTER_OPTIONS.filter((f) => f !== "all").map((f) => [f, 0]),
  );
  for (const a of apps) {
    const live = appLiveStatus(appStatuses, a);
    if (live in statusCounts) statusCounts[live]++;
  }
  const totalHandlers = sumOrNull(apps, (a) => (a.stats ? a.stats.handler_count + a.stats.job_count : null));
  const runsInWindow = sumOrNull(apps, totalRuns);
  const hasRateWindow = windowSeconds !== null && windowSeconds >= MIN_WINDOW_FOR_RATE_CALC;
  const runsPerHour = runsInWindow !== null && hasRateWindow ? runsInWindow / (windowSeconds / SECONDS_PER_HOUR) : null;

  const cells: StatsStripCell[] = [
    { label: "total", value: apps.length },
    { label: "running", value: statusCounts.running, tone: "ok" },
    { label: "failed", value: statusCounts.failed, tone: statusCounts.failed > 0 ? "err" : undefined },
    { label: "degraded", value: statusCounts.degraded, tone: statusCounts.degraded > 0 ? "warn" : undefined },
  ];

  if (isMobile) {
    cells.push({ label: "inactive", value: statusCounts.stopped + statusCounts.disabled });
  } else {
    cells.push({ label: "stopped", value: statusCounts.stopped });
    cells.push({ label: "disabled", value: statusCounts.disabled });
  }

  cells.push({ label: "handlers", value: totalHandlers ?? EMPTY_PLACEHOLDER });
  cells.push({ label: "runs / hr", value: runsPerHour !== null ? runsPerHour.toFixed(1) : EMPTY_PLACEHOLDER });
  return cells;
}

function StatusFilterContent({
  counts,
  active,
  onChange,
}: {
  counts: Record<string, number>;
  active: FilterId;
  onChange: (filter: FilterId) => void;
}) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  return (
    <div className="flex flex-col gap-0">
      {FILTER_OPTIONS.map((f) => {
        const count = f === "all" ? total : (counts[f] ?? 0);
        if (f !== "all" && count === 0) return null;
        const isActive = active === f;
        const tone = FILTER_TONES[f];
        return (
          <button
            key={f}
            type="button"
            className={cn(
              "cursor-pointer rounded-sm px-2 py-0.5 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
              isActive && "bg-accent font-medium text-foreground",
            )}
            aria-pressed={isActive}
            onClick={() => onChange(f)}
            data-testid={`filter-${f}`}
          >
            <span className="inline-flex w-full items-center gap-[var(--spacing-1-5)]">
              {tone && <StatusShape kind={tone} size={FILTER_SHAPE_SIZE} />}
              <span>{f}</span>
              <span className="ml-auto font-mono text-xs text-muted-foreground">{count}</span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

export function AppsPage() {
  useDocumentTitle("Apps");

  const appStatus = useAppStore((s) => s.appStatus);
  const timePreset = useAppStore((s) => s.timePreset);
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  const effectiveTimePreset = urlWindowParam ?? timePreset;
  const uptimeSeconds = useUptimeSeconds();
  const executionCompleted = useAppStore((s) => s.executionCompleted);
  const {
    data: gridData,
    error: gridError,
    isPending: gridLoading,
    isPlaceholderData: gridIsPlaceholder,
  } = useScopedQuery(queryKeys.appGrid(), (since, signal) => getAppGrid(since, signal), {
    // The apps list must render even when HA/WS is unreachable (design/specs/018-dashboard-without-ha) —
    // don't block on the restart epoch like other scoped views. Falls back to an all-time window until
    // it arrives, then refetches with the accurate restart-relative window.
    waitForRestartEpoch: false,
    // Keep the table populated during that refetch instead of dropping to the full-page spinner.
    placeholderData: keepPreviousData,
    // Otherwise the grid only refetches on execution events, so a transient failure's "—" cells
    // could stay on a quiet system indefinitely.
    refetchInterval: (query) => (hasFailedActivityPart(query.state.data) ? FAILED_PART_RETRY_MS : false),
  });

  useQueryInvalidator(executionCompleted, (events) => events !== null, queryKeys.appGrid());

  const isCompact = useMediaQuery(BREAKPOINT_SIDEBAR);
  const qp = useQueryParams();
  const rawFilter = qp.get("filter");
  const filter: FilterId = isFilterId(rawFilter) ? rawFilter : "all";
  const rawSort = qp.get("sort");
  const sort: AppSortState = {
    key: (rawSort !== null && VALID_SORT_KEYS.has(rawSort) ? rawSort : "status") as AppSortState["key"],
    dir: qp.get("dir") === "desc" ? "desc" : "asc",
  };
  const search = qp.get("search") ?? "";
  const handleSort = (newSort: AppSortState) =>
    qp.set({
      sort: newSort.key === "status" ? null : newSort.key,
      dir: newSort.dir === "asc" ? null : newSort.dir,
    });
  // SortHeader no longer renders the <th> itself (see sort-header.tsx) -- this hand-rolled
  // table owns the <th> element and computes aria-sort the same way handlers.tsx does.
  const ariaSortFor = (key: AppSortState["key"]) => (sort.key === key ? ARIA_SORT_FOR_DIRECTION[sort.dir] : undefined);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const toggleExpand = (appKey: string) => {
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(appKey)) next.delete(appKey);
      else next.add(appKey);
      return next;
    });
  };

  const allApps = (gridData?.apps ?? []).map(toAppRow);

  // The window the rows' runs cover. Placeholder rows (kept on screen while a new window refetches)
  // cover the previous window, so no rate is computed from them: runs/hr reads "—" until the refetch lands.
  let windowSeconds: number | null = null;
  if (uptimeSeconds !== null && !gridIsPlaceholder) {
    windowSeconds =
      effectiveTimePreset === "since-restart" ? uptimeSeconds : PRESET_WINDOW_SECONDS[effectiveTimePreset];
  }

  const statusCounts: Record<string, number> = {};
  for (const a of allApps) {
    const liveStatus = appLiveStatus(appStatus, a);
    statusCounts[liveStatus] = (statusCounts[liveStatus] ?? 0) + 1;
  }

  const uniqueStatuses = Object.keys(statusCounts);
  const allSameStatus = uniqueStatuses.length === 1;

  const clearFilters = () => qp.set({ filter: null, search: null });

  const columnFilters: ColumnFilters = {
    status: {
      active: filter !== "all",
      label: "Status",
      content: (
        <StatusFilterContent
          counts={statusCounts}
          active={filter}
          onChange={(newFilter) => qp.set({ filter: newFilter === "all" ? null : newFilter })}
        />
      ),
    },
  };

  const searchLower = search.toLowerCase();
  const filtered = allApps
    .filter((a) => {
      const liveStatus = appLiveStatus(appStatus, a);
      if (filter !== "all" && liveStatus !== filter) return false;
      if (
        searchLower &&
        !a.app_key.toLowerCase().includes(searchLower) &&
        !a.class_name.toLowerCase().includes(searchLower) &&
        !a.display_name.toLowerCase().includes(searchLower)
      )
        return false;
      return true;
    })
    .sort((a, b) => compareAppRows(a, b, sort, appStatus));

  if (gridLoading) return <Spinner />;

  if (gridError) {
    const isUnavailable = gridError instanceof ApiError && gridError.status === 503;
    return (
      <ErrorAlert data-testid="apps-load-error">
        {isUnavailable ? "Telemetry unavailable — the database is unreachable." : gridError.message}
      </ErrorAlert>
    );
  }

  const searchInput = (
    <input
      type="text"
      className={SEARCH_INPUT_CLASS}
      placeholder="search apps…"
      aria-label="Search apps"
      value={search}
      onInput={(e) => qp.set({ search: e.currentTarget.value || null })}
      data-testid="apps-search"
    />
  );

  const footer = (
    <TableFooter
      count={pluralize(filtered.length, "app")}
      columnFilters={columnFilters}
      onResetFilters={clearFilters}
    />
  );

  let emptyStateTitle = "no apps match this filter.";
  if (filter !== "all") emptyStateTitle = `no apps match status: ${filter}.`;
  else if (search) emptyStateTitle = `no apps match "${search}".`;

  return (
    <div className={PAGE_CLASS} data-testid="apps-page">
      {/* Header */}
      <div className={PAGE_HEADER_CLASS}>
        <h1 className={PAGE_TITLE_CLASS}>apps</h1>
        <div className="ml-auto flex gap-2 self-center">
          <ReloadChangedButton />
          <ReloadAllButton />
        </div>
      </div>

      <div className={TABLE_SECTION_CLASS}>
        <StatsStrip
          cells={buildAppsCells(allApps, appStatus, windowSeconds, isCompact)}
          cols={isCompact ? COMPACT_STATS_COLUMNS : undefined}
          data-testid="apps-stats-strip"
        />
        {searchInput}
        <TableCard footer={footer}>
          {filtered.length === 0 ? (
            <EmptyState title={emptyStateTitle}>
              {(filter !== "all" || search) && (
                <Button variant="link" size="sm" onClick={clearFilters}>
                  clear filters
                </Button>
              )}
            </EmptyState>
          ) : (
            <table
              className={cn(DATA_TABLE_CLASS, "[&_thead_th]:tracking-[var(--text-label-tracking-wide)]")}
              data-testid="apps-table"
            >
              <colgroup>
                {COLUMN_WIDTHS[isCompact ? "compact" : "full"].map(({ column, width }) => (
                  <col key={column} style={{ width }} />
                ))}
              </colgroup>
              <thead>
                <tr>
                  <th scope="col" aria-sort={ariaSortFor("name")}>
                    <SortHeader sort={sort} onSort={handleSort} sortKey="name">
                      app
                    </SortHeader>
                  </th>
                  <th scope="col" aria-sort={ariaSortFor("status")}>
                    <SortHeader
                      sort={sort}
                      onSort={handleSort}
                      sortKey="status"
                      ariaLabel="status"
                      filterContent={columnFilters.status.content}
                      hasActiveFilter={columnFilters.status.active}
                    >
                      status
                    </SortHeader>
                  </th>
                  <th scope="col" aria-sort={ariaSortFor("error")} className={cn(isCompact && "hidden")}>
                    <SortHeader sort={sort} onSort={handleSort} sortKey="error">
                      last error
                    </SortHeader>
                  </th>
                  <th scope="col" aria-sort={ariaSortFor("runs")} className={cn(isCompact && "hidden")}>
                    <SortHeader sort={sort} onSort={handleSort} sortKey="runs">
                      runs
                    </SortHeader>
                  </th>
                  <th scope="col" aria-sort={ariaSortFor("last")} className={cn(isCompact && "hidden")}>
                    <SortHeader sort={sort} onSort={handleSort} sortKey="last">
                      last fired
                    </SortHeader>
                  </th>
                  <th scope="col" className={cn(isCompact && "hidden")}>
                    actions
                  </th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((app) => (
                  <AppTableRow
                    key={app.app_key}
                    app={app}
                    appStatuses={appStatus}
                    isExpanded={app.instance_count > 1 && expanded.has(app.app_key)}
                    onToggle={() => toggleExpand(app.app_key)}
                    muteStatus={allSameStatus}
                    compact={isCompact}
                  />
                ))}
              </tbody>
            </table>
          )}
        </TableCard>
      </div>
    </div>
  );
}
