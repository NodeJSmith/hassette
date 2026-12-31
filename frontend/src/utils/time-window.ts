import type { TimePreset } from "../state/store";
import { MS_PER_SECOND } from "./format";

/** Window sizes in seconds for the fixed-window presets. */
export const PRESET_WINDOW_SECONDS: Record<Exclude<TimePreset, "since-restart">, number> = {
  "1h": 3600,
  "24h": 86400,
  "7d": 604800,
};

/**
 * Compute the `since` timestamp (Unix epoch seconds) for the given preset.
 *
 * Returns null only for "since-restart" when restartEpochSeconds is null
 * (WS connected message not yet received). Fixed-window presets (1h, 24h, 7d)
 * are independent of the restart and never block.
 */
export function resolveSince(preset: TimePreset, restartEpochSeconds: number | null): number | null {
  if (preset === "since-restart") {
    return restartEpochSeconds;
  }

  return Date.now() / MS_PER_SECOND - PRESET_WINDOW_SECONDS[preset];
}

/** What a page's headline says its counts cover, for each time range. */
export const RANGE_TEXT: Record<TimePreset, string> = {
  "since-restart": "since the last restart",
  "1h": "in the last hour",
  "24h": "in the last 24 hours",
  "7d": "in the last 7 days",
};

/** The same, when there's no start to the range. */
export const ALL_TIME_TEXT = "in the recorded history";

/** What an entity search says when it finds nothing. The range follows, since that's all it looked through. */
export const NO_MATCHING_CALLS = "No calls to a matching entity";
