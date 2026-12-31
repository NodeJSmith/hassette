import { type InfiniteData, keepPreviousData, useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { getLogCounts, getLogs, type LogCountsQuery, type LogPage, type LogsQuery } from "@/api/endpoints";
import { useQueryInvalidator, WS_DEBOUNCE_DELAY_MS, WS_DEBOUNCE_MAX_WAIT_MS } from "@/hooks/use-query-invalidator";
import { queryKeys } from "@/lib/query-keys";
import { type TimePreset, useAppStore } from "@/state/store";
import { resolveSince } from "@/utils/time-window";

import {
  countListed,
  handlerMethodsFor,
  type LogFilters,
  type LogScope,
  type LogSort,
  logsQuery,
  sumCounts,
} from "./logs-model";

export const PAGE_SIZE = 200;
/** How often the list asks whether anything new was logged, besides when the server says so. */
export const NEW_LINES_CHECK_MS = 5000;
/** How often a followed list and its counts are read again with nothing new, so old lines leave a range such as "the last hour". */
export const ROLL_RANGE_MS = 60_000;
/** The closest together the list reads itself again, however fast lines arrive. */
export const FOLLOW_MIN_GAP_MS = 2000;
const SEARCH_DEBOUNCE_MS = 250;

/** Both ends of the stretch a "Logs around this time" view covers, in epoch seconds. */
export interface LogWindow {
  since: number;
  until: number;
}

interface PageParam {
  cursor: string | null;
  since: number | null;
}

/** A page with the time range it was read for, so a headline's words match the lines still on screen. */
export type ScopedPage = LogPage & { since: number | null; preset: TimePreset };

interface UseLogDataParams {
  filters: LogFilters;
  sort: LogSort;
  scope: LogScope;
  /** Set around a moment. Unset, the list follows the selected time range. */
  window: LogWindow | null;
  /** While any line is open, new ones wait to be asked for. */
  openIds: readonly number[];
}

/** Counts of what was logged since the list was read. Asks again on a timer, and when the server hints at new lines. */
function useArrivals(query: LogCountsQuery, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.newLogCounts(query),
    queryFn: ({ signal }) => getLogCounts(query, signal),
    enabled,
    refetchInterval: NEW_LINES_CHECK_MS,
  });
}

/** Counts for one query, once there's a snapshot to bound them by. */
function useLogCounts(query: LogCountsQuery, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.logCounts(query),
    queryFn: ({ signal }) => getLogCounts(query, signal),
    enabled,
    placeholderData: keepPreviousData,
    // A quiet log never changes this query's key, so it asks again itself: after a failure, and because a line's
    // handler is known only once its run is saved, which can be after the line.
    refetchInterval: (current) => (current.state.status === "error" ? NEW_LINES_CHECK_MS : ROLL_RANGE_MS),
  });
}

function useDebounced(value: string, delayMs: number): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return value === "" ? value : settled;
}

export function useLogData({ filters: typed, sort, scope, window: stretch, openIds }: UseLogDataParams) {
  const queryClient = useQueryClient();
  const search = useDebounced(typed.search, SEARCH_DEBOUNCE_MS);
  const filters = { ...typed, search };

  const preset = useAppStore((s) => s.urlWindowParam ?? s.timePreset);
  const restartEpoch = useAppStore((s) => s.restartEpochSeconds);
  const logHintVersion = useAppStore((s) => s.logHintVersion);
  const waiting = !stretch && preset === "since-restart" && restartEpoch === null;
  const range = stretch ?? { preset, restartEpoch: preset === "since-restart" ? restartEpoch : null };
  const sinceNow = () => (stretch ? stretch.since : resolveSince(preset, restartEpoch));

  const scoped: LogCountsQuery = {
    app_key: scope.appKey,
    instance_name: scope.instanceName,
    until: stretch?.until,
  };

  // A handler is picked by its method name; the server takes full names, which the counts have.
  const handlerNames = useQuery({
    queryKey: queryKeys.logCounts({ ...scoped, range, names: true }),
    queryFn: ({ signal }) => getLogCounts({ ...scoped, since: sinceNow() ?? undefined }, signal),
    enabled: !waiting && typed.handler !== "",
    placeholderData: keepPreviousData,
    // A job and a handler can share a name, and the second may not have logged yet.
    refetchInterval: NEW_LINES_CHECK_MS,
  });
  const methods = handlerNames.data ? handlerMethodsFor(handlerNames.data.groups, filters.handler) : [];
  // A name nothing in the range goes by would otherwise drop the filter; send it as it is, which lists nothing.
  const handlerMethods = methods.length ? methods : [filters.handler];

  const query: LogsQuery = logsQuery(filters, sort, scope, handlerMethods);
  const listKey = queryKeys.logs({ ...query, range });
  // A list takes new lines by itself only while nobody is reading further into it, and only if they'd be on screen.
  const takesNewLines = ({ pages }: InfiniteData<ScopedPage, PageParam>) =>
    pages.length === 1 &&
    (sort === "newest" || pages[0].next_cursor === null) &&
    !pages[0].entries.some((entry) => openIds.includes(entry.id));
  const list = useInfiniteQuery({
    queryKey: listKey,
    queryFn: async ({ pageParam, signal }): Promise<ScopedPage> => {
      // Later pages keep the first page's start, so the range doesn't move while someone reads on.
      const since = pageParam.cursor === null ? sinceNow() : pageParam.since;
      const page = await getLogs(
        {
          ...query,
          since: since ?? undefined,
          until: stretch?.until,
          cursor: pageParam.cursor ?? undefined,
          limit: PAGE_SIZE,
        },
        signal,
      );
      return { ...page, since, preset };
    },
    initialPageParam: { cursor: null, since: null } as PageParam,
    getNextPageParam: (last): PageParam | undefined =>
      last.next_cursor === null ? undefined : { cursor: last.next_cursor, since: last.since },
    enabled: !waiting && (typed.handler === "" || handlerNames.data !== undefined),
    placeholderData: keepPreviousData,
    refetchOnMount: "always",
    refetchInterval: (current) => {
      const { data, status } = current.state;
      // With no first page there's nothing to count arrivals against, so a failed read tries again by itself.
      if (!data) return status === "error" ? NEW_LINES_CHECK_MS : false;
      return stretch || !takesNewLines(data) ? false : ROLL_RANGE_MS;
    },
  });

  const first = list.data?.pages[0];
  const snapshot = first?.snapshot_id;
  const counted = { ...scoped, since: first?.since ?? undefined, up_to_id: snapshot };

  // What the dropdowns count, and what the headline does, which the search doesn't change.
  const counts = useLogCounts({ ...counted, search: filters.search || undefined }, snapshot !== undefined);
  const totals = useLogCounts(counted, snapshot !== undefined);

  const arrivalsQuery = { ...scoped, since: first?.since ?? undefined, after_id: snapshot };
  const canCount = snapshot !== undefined && !list.isPlaceholderData;
  // Every new line, which the headline counts, and those the search matches, which the list can show. With no
  // search the two are one query.
  const arrived = useArrivals(arrivalsQuery, canCount);
  const matched = useArrivals({ ...arrivalsQuery, search: filters.search || undefined }, canCount);
  useQueryInvalidator(
    logHintVersion,
    (version) => version > 0,
    queryKeys.newLogCounts.prefix,
    WS_DEBOUNCE_DELAY_MS,
    WS_DEBOUNCE_MAX_WAIT_MS,
    // Under steady logging, hints come faster than a slow count is answered.
    { cancelRefetch: false },
  );

  // Rows left over from before a handler was picked aren't that handler's.
  const unfiltered = handlerNames.isError && list.isPlaceholderData;
  const entries = unfiltered ? [] : (list.data?.pages.flatMap((page) => page.entries) ?? []);
  const arrivedCount = arrived.data ? sumCounts(arrived.data.groups) : 0;
  const fresh = matched.data ? countListed(matched.data.groups, filters, scope) : 0;
  const follows = !list.data || takesNewLines(list.data);
  const { refetch, isFetching, dataUpdatedAt, errorUpdatedAt } = list;

  useEffect(() => {
    // Any new line moves the snapshot on, so the dropdowns count it even when these filters don't list it.
    if (!follows || arrivedCount === 0 || isFetching) return;
    // Spaced from the last read, failed or not, so steady logging or a broken server can't make it spin.
    const wait = Math.max(dataUpdatedAt, errorUpdatedAt) + FOLLOW_MIN_GAP_MS - Date.now();
    const timer = setTimeout(() => void refetch(), Math.max(0, wait));
    return () => clearTimeout(timer);
  }, [follows, arrivedCount, isFetching, dataUpdatedAt, errorUpdatedAt, refetch]);

  /** Starts over from the first page, which has the new lines. */
  function showNew() {
    queryClient.setQueryData<InfiniteData<ScopedPage, PageParam>>(
      listKey,
      (data) => data && { pages: data.pages.slice(0, 1), pageParams: data.pageParams.slice(0, 1) },
    );
    void refetch();
  }

  return {
    list,
    listKey,
    entries,
    /** The range the lines on screen were read for. */
    preset: first?.preset ?? preset,
    since: first?.since ?? null,
    counts: counts.data?.groups,
    // With what's arrived since, so the headline is current while the list waits for its reader.
    totals: totals.data && [...totals.data.groups, ...(arrived.data?.groups ?? [])],
    countsError: counts.error ?? totals.error,
    handlerError: handlerNames.error,
    fresh: follows ? 0 : fresh,
    showNew,
  };
}
