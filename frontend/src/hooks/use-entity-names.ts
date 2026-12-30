import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";

import { getEntityNames } from "@/api/endpoints";
import { queryKeys } from "@/lib/query-keys";
import type { EntityName } from "@/utils/run-description";

/** Names change rarely, and a rename showing a few minutes late costs nothing. */
const ENTITY_NAMES_STALE_MS = 300_000;

/** Looks up an entity's friendly name. Returns the id itself while loading, on failure, or for an unnamed entity. */
export function useEntityNames(): EntityName {
  const { data } = useQuery({
    queryKey: queryKeys.entityNames(),
    queryFn: ({ signal }) => getEntityNames(signal),
    staleTime: ENTITY_NAMES_STALE_MS,
  });
  const names = data?.names;
  return useCallback((entityId: string) => names?.[entityId] ?? entityId, [names]);
}
