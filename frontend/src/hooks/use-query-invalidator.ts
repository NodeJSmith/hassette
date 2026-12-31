import { type QueryClient, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

/**
 * Debounce delay for WebSocket-triggered cache invalidations.
 * Trailing edge: invalidation fires 500ms after the last matching WS event.
 */
export const WS_DEBOUNCE_DELAY_MS = 500;

/**
 * Maximum wait for WebSocket-triggered cache invalidations.
 * Caps invalidation frequency at one call per 1500ms even during sustained event bursts.
 * Without this, events arriving every 400ms would reset the 500ms trailing timer
 * indefinitely, causing zero invalidations during sustained activity.
 */
export const WS_DEBOUNCE_MAX_WAIT_MS = 1500;

/**
 * Refetch every query under `queryKey`, never running a second copy of one.
 *
 * The server finishes a request the page dropped, so cancelling one and sending it again under steady events would
 * pile up work faster than it clears. A request in flight may predate the event, so its query is read again after it.
 */
function refreshAfterCurrent(queryClient: QueryClient, queryKey: readonly unknown[]): void {
  const inFlight = queryClient.getQueryCache().findAll({ queryKey, fetchStatus: "fetching" });
  void queryClient.invalidateQueries({ queryKey }, { cancelRefetch: false });
  for (const query of inFlight) {
    const readAgain = () =>
      queryClient.invalidateQueries({ queryKey: query.queryKey, exact: true }, { cancelRefetch: false });
    void query.promise?.then(readAgain, readAgain);
  }
}

/**
 * Watches a value (typically a Zustand-selected field), applies a filter function, and refreshes the queries
 * under `queryKey` after a debounce.
 *
 * Debounce algorithm:
 * - Trailing timer: resets on each matching event; fires `delayMs` after the last event.
 * - Max-wait timer: starts on the first matching event; fires after `maxWaitMs` regardless
 *   of subsequent events. Does NOT reset on subsequent matching events.
 *
 * A request already in flight finishes first, and is then sent once more; see `refreshAfterCurrent`.
 */
export function useQueryInvalidator<T>(
  value: T,
  filterFn: (value: T) => boolean,
  queryKey: readonly unknown[],
  delayMs: number = WS_DEBOUNCE_DELAY_MS,
  maxWaitMs: number = WS_DEBOUNCE_MAX_WAIT_MS,
): void {
  const queryClient = useQueryClient();
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const maxTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const queryClientRef = useRef(queryClient);
  queryClientRef.current = queryClient;
  const queryKeyRef = useRef(queryKey);
  queryKeyRef.current = queryKey;
  const delayMsRef = useRef(delayMs);
  delayMsRef.current = delayMs;
  const maxWaitMsRef = useRef(maxWaitMs);
  maxWaitMsRef.current = maxWaitMs;

  const filterFnRef = useRef(filterFn);
  filterFnRef.current = filterFn;

  // Skip the mount run — only react to a subsequent change of `value`, not the initial
  // render. Without this, a filterFn that matches the initial value would fire a spurious
  // invalidation before any real event has occurred.
  const isMountRef = useRef(true);

  const fireRef = useRef(() => {});
  fireRef.current = () => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (maxTimerRef.current !== null) {
      clearTimeout(maxTimerRef.current);
      maxTimerRef.current = null;
    }
    refreshAfterCurrent(queryClientRef.current, queryKeyRef.current);
  };

  useEffect(() => {
    if (isMountRef.current) {
      isMountRef.current = false;
      return;
    }
    if (!filterFnRef.current(value)) return;

    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
    }
    timerRef.current = setTimeout(() => fireRef.current(), delayMsRef.current);

    if (maxTimerRef.current === null) {
      maxTimerRef.current = setTimeout(() => fireRef.current(), maxWaitMsRef.current);
    }
  }, [value]);

  const serializedKey = JSON.stringify(queryKey);
  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      if (maxTimerRef.current !== null) {
        clearTimeout(maxTimerRef.current);
        maxTimerRef.current = null;
      }
    };
  }, [serializedKey]);
}
