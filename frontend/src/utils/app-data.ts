import type {
  AppActivity,
  AppGridResponse,
  AppManifest,
  AppStatus,
  NeedsRestart,
  ResourceStatus,
  TimelineResponse,
} from "@/api/endpoints";
import { type AppStatusEntry, appStatusKey, type LiveAppStatus } from "@/state/store";

import type { Sentence } from "./run-description";

/** Whether rows may be missing from a timeline page: it lists losses, or they couldn't be read. */
export function hasLosses(losses: TimelineResponse["losses"] | undefined): boolean {
  return losses === null || (losses !== undefined && losses.length > 0);
}

/** Why an app with the `only_app` block reason isn't running. `--app` sets `only_apps`, so either can be the cause. */
export const LEFT_OUT: Sentence = ["Left out by ", { code: "only_apps" }, " or ", { code: "--app" }];

/** Whether a block was asked for, by naming the apps to run, rather than being something to fix. */
export function isLeftOut(blockReason: string | null | undefined): boolean {
  return blockReason === "only_app";
}

/** `AppActivity` parts the server computes only for a request with a `since`; `null` otherwise.
 *  Mirrors `WINDOWED_ACTIVITY_PARTS` in `hassette_wire.telemetry`. */
const WINDOWED_ACTIVITY_PARTS: ReadonlySet<keyof AppActivity> = new Set(["activity_buckets", "last_error"]);
/** Every `AppActivity` part; a `Record` over the type's keys, so adding a part is a compile error here. */
const ACTIVITY_PART_KEYS: Record<keyof AppActivity, true> = {
  stats: true,
  activity_buckets: true,
  last_error: true,
  blocking_event_count: true,
  newest_run: true,
  last_action: true,
  refused_calls: true,
};
// `Object.keys` returns `string[]`; this guard narrows it back to the part names without a cast.
const isActivityPart = (key: string): key is keyof AppActivity =>
  Object.prototype.hasOwnProperty.call(ACTIVITY_PART_KEYS, key);
const ACTIVITY_PARTS = Object.keys(ACTIVITY_PART_KEYS).filter(isActivityPart);

/** True when some row is missing a part the request asked for, i.e. an enrichment failed. A windowed
 *  part is only asked for when the response's `since` echo is set; without one, its `null` means
 *  "not computed", not a failure. */
export function hasFailedActivityPart(grid: AppGridResponse | undefined): boolean {
  if (!grid) return false;
  // The response's `since` echo, not the page's own preset: it states what the server computed.
  const windowed = grid.since !== null && grid.since !== undefined;
  const requested = ACTIVITY_PARTS.filter((part) => windowed || !WINDOWED_ACTIVITY_PARTS.has(part));
  return grid.apps.some(({ activity }) => requested.some((part) => activity[part] === null));
}

/** The snapshot fields a live delta is compared against: the app key and the revision the row was read at. */
type StatusRow = Pick<AppManifest, "app_key" | "status_revision">;

/** The apply rule for every `app_status_changed` delta: it wins only when strictly newer than the snapshot row, so a
 *  tie goes to the row. Writes that send no delta (blocking, config changes, registration) bump the revision too and
 *  reach the row through the `apps_changed` refetch, so they come out right with no special case. */
function isNewer(entry: { status_revision: number } | undefined, row: StatusRow): boolean {
  return entry !== undefined && entry.status_revision > row.status_revision;
}

/** The instance's stored delta when it applies over `row`, else `undefined`. */
function liveInstanceEntry(live: LiveAppStatus, row: StatusRow, instanceName: string): AppStatusEntry | undefined {
  const entry = live.instances[appStatusKey(row.app_key, instanceName)];
  return isNewer(entry, row) ? entry : undefined;
}

/** The app's status: the server rollup from the newest delta when it applies over `row`, else the row's own. */
export function appLiveStatus(live: LiveAppStatus, row: StatusRow & Pick<AppManifest, "status">): AppStatus {
  const entry = live.apps[row.app_key];
  return entry !== undefined && isNewer(entry, row) ? entry.app_status : row.status;
}

/** One instance's status: its delta's when it applies over `row`, else the snapshot instance's own. */
export function instanceLiveStatus(
  live: LiveAppStatus,
  row: StatusRow,
  inst: { instance_name: string; status: ResourceStatus },
): ResourceStatus {
  return liveInstanceEntry(live, row, inst.instance_name)?.status ?? inst.status;
}

/**
 * Why an app isn't up: its failed instance's error, else the message rolled up for the whole app, which has no type
 * on record. An applying delta's `exception` is authoritative, including `null` (the instance recovered). An exception
 * raised without a message leaves an empty one, and its type still says something.
 */
export function startFailure(
  live: LiveAppStatus,
  app: StatusRow & { error_message?: string | null },
  failed: { instance_name: string; error_message?: string | null; error_type?: string | null } | undefined,
): { errorType: string | null; message: string | null } {
  const entry = failed && liveInstanceEntry(live, app, failed.instance_name);
  const message = entry ? entry.exception : failed?.error_message;
  if (message === null || message === undefined) return { errorType: null, message: app.error_message ?? null };
  return { errorType: (entry ? entry.exception_type : failed?.error_type) ?? null, message };
}

/** One instance's needs-restart flag: an applying delta's, else the snapshot instance's. A newer delta with no flag
 *  does clear a cached one: revisions order the two, so the delta is the later write. */
export function instanceLiveNeedsRestart(
  live: LiveAppStatus,
  row: StatusRow,
  inst: { instance_name: string; needs_restart?: NeedsRestart | null },
): NeedsRestart | null {
  const entry = liveInstanceEntry(live, row, inst.instance_name);
  return entry ? (entry.needs_restart ?? null) : (inst.needs_restart ?? null);
}

/** An app's needs-restart summary for its row: how many instances are flagged, and the flag itself when
 *  exactly one is, so the row can show that instance's reason. Counts only the row's own instances. */
export function appNeedsRestart(
  live: LiveAppStatus,
  row: StatusRow & { instances: NonNullable<AppManifest["instances"]> },
): { count: number; flag: NeedsRestart | null } {
  const flags = row.instances.flatMap((inst) => {
    const flag = instanceLiveNeedsRestart(live, row, inst);
    return flag ? [flag] : [];
  });
  return { count: flags.length, flag: flags.length === 1 ? flags[0] : null };
}
