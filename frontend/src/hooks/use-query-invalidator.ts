import { useQueryClient } from "@tanstack/react-query";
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
 * Watches a value (typically a Zustand-selected field), applies a filter function, and calls
 * `queryClient.invalidateQueries({ queryKey })` after a debounce.
 *
 * Debounce algorithm:
 * - Trailing timer: resets on each matching event; fires `delayMs` after the last event.
 * - Max-wait timer: starts on the first matching event; fires after `maxWaitMs` regardless
 *   of subsequent events. Does NOT reset on subsequent matching events.
 *
 * A request already in flight is cancelled and sent again, since it may predate the event. With
 * `cancelRefetch: false` it finishes instead, for a request that can take longer than `maxWaitMs`
 * and would otherwise never finish under sustained events. Such a query needs its own
 * `refetchInterval` to pick up what the request in flight missed.
 */
export function useQueryInvalidator<T>(
  value: T,
  filterFn: (value: T) => boolean,
  queryKey: readonly unknown[],
  delayMs: number = WS_DEBOUNCE_DELAY_MS,
  maxWaitMs: number = WS_DEBOUNCE_MAX_WAIT_MS,
  options?: { cancelRefetch: boolean },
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

  const optionsRef = useRef(options);
  optionsRef.current = options;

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
    void queryClientRef.current.invalidateQueries({ queryKey: queryKeyRef.current }, optionsRef.current);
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
