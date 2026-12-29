import { useAppStore } from "../state/store";
import { MS_PER_SECOND } from "../utils/format";

/** Seconds since the server's last known start, as of this render, or null before the first WS
 * connect. It keeps counting while disconnected; the next connect corrects it. */
export function useUptimeSeconds(): number | null {
  // Selecting tick re-renders the caller periodically, so the value keeps advancing.
  useAppStore((s) => s.tick);
  const restartEpochSeconds = useAppStore((s) => s.restartEpochSeconds);
  if (restartEpochSeconds === null) return null;
  return Date.now() / MS_PER_SECOND - restartEpochSeconds;
}
