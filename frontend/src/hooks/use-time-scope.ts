import { useAppStore } from "@/state/store";
import { resolveSince } from "@/utils/time-window";

/**
 * The selected time range. `useScopedQuery` is built on it; use it directly for a query that hook can't hold, such
 * as a paged one. `key` goes in the query key and `since()` in the query function; `ready` is false while the
 * since-restart range awaits the restart time. The restart time is in `key` only for since-restart, where it's the
 * range's start, so other ranges keep their cache across reconnects.
 */
export function useTimeScope() {
  const timePreset = useAppStore((s) => s.timePreset);
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  const restartEpochSeconds = useAppStore((s) => s.restartEpochSeconds);
  const preset = urlWindowParam ?? timePreset;
  return {
    preset,
    key: preset === "since-restart" ? [preset, restartEpochSeconds] : [preset],
    ready: preset !== "since-restart" || restartEpochSeconds !== null,
    since: () => resolveSince(preset, restartEpochSeconds),
  };
}
