import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import { ApiError, SERVICE_UNAVAILABLE_STATUS, unauthorizedOutcome } from "@/api/client";
import { getCounterHistory, getDiagnosticsHistory, getSystemStatus } from "@/api/endpoints";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { findDiagnosticsPartById, FREEZES } from "@/utils/hassette-parts";
import { ALL_TIME_TEXT, RANGE_TEXT } from "@/utils/time-window";

import { counterRows } from "./counters-model";
import type { Service } from "./health-model";

/** Freezes and lost records arrive without a WebSocket message, so the page asks again this often. */
export const DIAGNOSTICS_REFETCH_MS = 10_000;

/** What the database said to one request: the data, or why there's none. */
type Answer<T> = { data: T; failure: null } | { data: null; failure: { unreadable: boolean; message: string } };

/**
 * A failure is kept as an answer, not thrown: a failed query with no data goes back to "pending" on every refetch,
 * and the page would forget what it just learned. A 401 is still thrown, for the sign-in handling.
 */
async function answered<T>(request: Promise<T>): Promise<Answer<T>> {
  try {
    return { data: await request, failure: null };
  } catch (error) {
    // A request cancelled for a newer one isn't a failure to report.
    const cancelled = error instanceof DOMException && error.name === "AbortError";
    if (cancelled || unauthorizedOutcome(error)) throw error;
    const unreadable = error instanceof ApiError && error.status === SERVICE_UNAVAILABLE_STATUS;
    return { data: null, failure: { unreadable, message: error instanceof Error ? error.message : String(error) } };
  }
}

/** A failed request in the page's words, or null when there's nothing to say. */
function problem(answer: Answer<unknown> | undefined, what: string): string | null {
  if (!answer?.failure) return null;
  if (answer.failure.unreadable) return `${what} can’t be read from the database.`;
  return `${what} couldn’t load: ${answer.failure.message}`;
}

/**
 * Everything the Diagnostics page reads. Hassette's status comes from memory and the history from the database, so
 * the first still answers when the database is the part that failed.
 */
export function useDiagnosticsData() {
  const timePreset = useAppStore((s) => s.timePreset);
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  const preset = urlWindowParam ?? timePreset;
  const serviceStatus = useAppStore((s) => s.serviceStatus);
  const telemetryDegraded = useAppStore((s) => s.telemetryDegraded);

  const status = useQuery({
    queryKey: queryKeys.systemStatus(),
    queryFn: ({ signal }) => getSystemStatus(signal),
    // Nothing announces the moment apps are released, so ask until they are.
    refetchInterval: (query) => (query.state.data?.bootstrap_released === false ? DIAGNOSTICS_REFETCH_MS : false),
  });
  // One query for both, so the counts on screen never belong to a different time range from the activity.
  const database = useScopedQuery(
    queryKeys.diagnosticsDatabase(),
    async (since, signal) => {
      // Until the restart time is known the range is everything, for the counts as for the activity.
      const currentSession = preset === "since-restart" && since !== null;
      const [history, counters] = await Promise.all([
        answered(getDiagnosticsHistory(since, signal)),
        answered(getCounterHistory(currentSession ? null : since, currentSession, signal)),
      ]);
      // The preset travels with the answers, so what stays on screen while a new range loads keeps its own words.
      return { preset, since, history, counters };
    },
    {
      // The page has to say what's wrong while Hassette is unreachable, so it doesn't wait for the restart time.
      waitForRestartEpoch: false,
      refetchInterval: DIAGNOSTICS_REFETCH_MS,
      placeholderData: keepPreviousData,
      // The next refetch tries again, so a failure is shown at once rather than after the retries.
      retry: false,
    },
  );

  const historyAnswer = database.data?.history;
  const countersAnswer = database.data?.counters;
  const counterData = countersAnswer?.data;
  const historyUnreadable =
    telemetryDegraded || historyAnswer?.failure?.unreadable === true || countersAnswer?.failure?.unreadable === true;

  const shownPreset = database.data?.preset ?? preset;
  const range = database.data?.since === null ? ALL_TIME_TEXT : RANGE_TEXT[shownPreset];
  const rows = useMemo(
    () => (counterData ? counterRows(counterData.counters, counterData.slices) : undefined),
    [counterData],
  );

  const services: Service[] = (status.data?.services ?? []).flatMap((service) => {
    // A server newer than this page can name a part it has no row for.
    const part = findDiagnosticsPartById(service.part)?.name;
    if (!part) return [];
    const live = serviceStatus[service.name];
    return {
      name: service.name,
      part,
      status: live?.status ?? service.status,
      error: (live ? live.exception : service.error) ?? null,
      reason: (live ? live.ready_phase : service.ready_phase) ?? null,
    };
  });

  return {
    status: status.data,
    // A refresh that failed leaves the last answer in place, which is no longer known to be true.
    statusError: status.error?.message ?? null,
    statusUpdatedAt: status.dataUpdatedAt,
    loading: status.isPending,
    services,
    history: historyAnswer?.data ?? undefined,
    /** True until the database has answered for both the history and the counts, well or badly. */
    historyPending: database.isPending,
    historyError: problem(historyAnswer, "Activity"),
    freezesError: problem(historyAnswer, FREEZES.name),
    counters: rows,
    countersError: problem(countersAnswer, "The counts"),
    historyUnreadable,
    sinceRestart: shownPreset === "since-restart",
    range,
  };
}
