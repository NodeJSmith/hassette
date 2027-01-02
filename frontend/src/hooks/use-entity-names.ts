import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";

import { getEntityNames } from "@/api/endpoints";
import { queryKeys } from "@/lib/query-keys";
import type { EntityName } from "@/utils/run-description";

/** Names change rarely, and a rename showing a few minutes late costs nothing. */
export const ENTITY_NAMES_REFRESH_MS = 300_000;
/** The server answers empty until it has read Home Assistant's states, so an empty answer is asked again soon. */
export const ENTITY_NAMES_RETRY_MS = 10_000;

/** Looks up an entity's friendly name. Returns the id itself while loading, on failure, or for an unnamed entity. */
export function useEntityNames(): EntityName {
  const { data } = useQuery({
    queryKey: queryKeys.entityNames(),
    queryFn: ({ signal }) => getEntityNames(signal),
    staleTime: ENTITY_NAMES_REFRESH_MS,
    refetchInterval: (query) =>
      Object.keys(query.state.data?.names ?? {}).length > 0 ? ENTITY_NAMES_REFRESH_MS : ENTITY_NAMES_RETRY_MS,
  });
  const names = data?.names;
  return useCallback((entityId: string) => names?.[entityId] ?? entityId, [names]);
}
