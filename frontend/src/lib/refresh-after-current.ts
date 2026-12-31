import type { QueryClient } from "@tanstack/react-query";

/**
 * Refetch every query under `queryKey`, never running a second copy of one.
 *
 * The server finishes a request the page dropped, so cancelling one and sending it again under steady events would
 * pile up work faster than it clears. A request in flight may predate the event, so its query is read again after it.
 */
export function refreshAfterCurrent(queryClient: QueryClient, queryKey: readonly unknown[]): void {
  const inFlight = queryClient.getQueryCache().findAll({ queryKey, fetchStatus: "fetching" });
  void queryClient.invalidateQueries({ queryKey }, { cancelRefetch: false });
  // Several events can wait for the same request. They read again together, which the first one starts and the rest join.
  for (const query of inFlight) {
    const readAgain = () =>
      queryClient.invalidateQueries({ queryKey: query.queryKey, exact: true }, { cancelRefetch: false });
    void query.promise?.then(readAgain, readAgain);
  }
}
