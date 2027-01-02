import { keepPreviousData, useQuery, type UseQueryOptions, type UseQueryResult } from "@tanstack/react-query";

import { useTimeScope } from "./use-time-scope";

export interface UseScopedQueryOptions<T = unknown> {
  placeholderData?: typeof keepPreviousData;
  /** Skip the query entirely (e.g. the current route has no need for this data). */
  enabled?: boolean;
  /**
   * When false, a `since-restart` query fires immediately with an all-time window
   * (`since=null`) instead of blocking until the WS connected message sets
   * `restartEpochSeconds`. The query key still includes the epoch, so it refetches with
   * the accurate restart-relative window as soon as the epoch arrives.
   *
   * Use for views that must render before HA/WS connects (e.g. the apps list, which
   * degrades gracefully with an all-time window). Leave at the default `true` for
   * views where an all-time fallback would be misleading. Default true.
   */
  waitForRestartEpoch?: boolean;
  /**
   * Forwarded to `useQuery`'s own `refetchInterval` — a fixed cadence, or a function of the query
   * that returns a cadence or `false`, so a caller can poll only while its data calls for it (the
   * Apps grid polls while an enrichment failure is on screen). TanStack stops interval refetches
   * automatically once the query is disabled (e.g. by `waitForRestartEpoch`'s gate), so callers don't
   * need to guard this themselves.
   */
  refetchInterval?: UseQueryOptions<T>["refetchInterval"];
  /**
   * Forwarded to `useQuery`'s own `refetchOnMount`. TanStack's default (`true`) only refetches
   * on mount if the cached entry is past `staleTime` — a remount inside that window silently
   * serves stale cached data with no network request. Pass `"always"` for a query whose
   * mount-time freshness matters more than avoiding a redundant fetch (e.g. one that tracks
   * external notifications that can arrive while unmounted, where a skipped fetch means those
   * notifications are lost, not just delayed).
   */
  refetchOnMount?: boolean | "always";
  /** Forwarded to `useQuery`. Pass `false` where a failure is itself something to show, without waiting out the retries. */
  retry?: boolean;
}

/**
 * Whether the last answer to a query was a failure. `isError` alone forgets that while it asks again: a query with no
 * data of its own goes back to "pending", or shows the previous range's data as if it had succeeded.
 */
export function lastFetchFailed({
  isError,
  errorUpdatedAt,
  data,
  isPlaceholderData,
}: Pick<UseQueryResult, "isError" | "errorUpdatedAt" | "data" | "isPlaceholderData">): boolean {
  return isError || (errorUpdatedAt > 0 && (data === undefined || isPlaceholderData));
}

/**
 * Wraps `useQuery` with time-window scoping.
 *
 * Reads the selected preset and `restartEpochSeconds` from the app store, computes the
 * `since` timestamp using `resolveSince`, and gates fetching via `enabled`.
 *
 * Query key strategy:
 * - For `since-restart`: `[...baseKey, preset, restartEpochSeconds]` — the epoch is the
 *   window boundary and must be in the key so a new fetch fires when a reconnect changes it.
 * - For fixed-window presets: `[...baseKey, preset]` — the epoch is irrelevant; omitting it
 *   preserves cache entries across reconnects.
 *
 * @param baseKey  Stable query key prefix (e.g., `["app-listeners", appKey]`).
 * @param fetcher  Function accepting a `since` epoch-seconds timestamp.
 * @param options  Optional; see `UseScopedQueryOptions` for details. `placeholderData` for
 *   stale-while-revalidate behavior, `enabled` to skip the query, `waitForRestartEpoch` to opt out of the
 *   since-restart blocking gate, and `refetchInterval` / `refetchOnMount`, forwarded to `useQuery`.
 * @returns The usual `useQuery` result, plus the fully-resolved `queryKey` (baseKey + preset +
 *   epoch-if-since-restart). This is the single source of truth for "what scope is this query
 *   currently showing" — a caller that needs to detect a scope change (e.g. to invalidate a
 *   derived snapshot) should compare this key, not re-derive its own copy of the preset/epoch
 *   logic above, since two independent copies of that logic drift apart silently.
 */
export function useScopedQuery<T>(
  baseKey: readonly unknown[],
  fetcher: (since: number | null, signal: AbortSignal) => Promise<T>,
  options?: UseScopedQueryOptions<T>,
): UseQueryResult<T> & { queryKey: readonly unknown[] } {
  const scope = useTimeScope();
  // Block fetches for since-restart until the WS connected message sets the restart epoch,
  // unless the caller opted out via waitForRestartEpoch: false.
  const waitingForRestartEpoch = (options?.waitForRestartEpoch ?? true) && !scope.ready;
  const queryKey = [...baseKey, ...scope.key] as const;

  const result = useQuery<T>({
    queryKey,
    queryFn: ({ signal }) => {
      // An all-time window (since=null) when waitForRestartEpoch opted out of the blocking gate above and the
      // epoch hasn't arrived yet.
      return fetcher(scope.since(), signal);
    },
    // Picked individually rather than `...options` — a blind spread would also forward
    // waitForRestartEpoch, which useQuery doesn't recognize. Add new UseScopedQueryOptions fields here too.
    placeholderData: options?.placeholderData,
    enabled: !waitingForRestartEpoch && (options?.enabled ?? true),
    refetchInterval: options?.refetchInterval,
    refetchOnMount: options?.refetchOnMount,
    ...(options?.retry !== undefined && { retry: options.retry }),
  });

  return { ...result, queryKey };
}
