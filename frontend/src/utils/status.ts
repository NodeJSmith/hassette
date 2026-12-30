import type { AppStatus, ResourceStatus } from "../api/endpoints";

/** Legacy frontend-only status value, not present in either backend enum — kept for
 * `INACTIVE_STATUSES` and the maps below that accept it. See `INACTIVE_STATUSES`. */
type ShuttingDownStatus = "shutting_down";

/** Defensive placeholder used while a live status hasn't loaded yet (e.g. `ActionButtons`' `status` prop) — not a
 * backend enum value. */
type UnknownStatus = "unknown";

/**
 * True for statuses that represent an app-level failure and should surface in the
 * `FailedAppsAlert` failure banner. Typed as a `Record` over the full
 * `AppStatus | ResourceStatus` union (rather than an ad hoc `===`/`||` chain) so a future
 * status variant that should trigger the alert is a compile-time error if omitted here.
 */
export const IS_FAILURE_STATUS = {
  disabled: false,
  blocked: false,
  degraded: true,
  running: false,
  failed: true,
  stopped: false,
  not_started: false,
  starting: false,
  stopping: false,
  crashed: true,
} satisfies Record<AppStatus | ResourceStatus, boolean>;

export function isFailureStatus(status: AppStatus | ResourceStatus): boolean {
  return IS_FAILURE_STATUS[status] ?? false;
}

/** Status key type for the per-app Start/Stop action-enablement maps below, and for
 * `ActionButtons`' own `status` prop. */
export type ActionButtonStatusKey = AppStatus | ResourceStatus | UnknownStatus;

/**
 * True for statuses from which "Start" is a valid action. Record/satisfies instead of an ad hoc
 * `===` chain so a future status variant that should enable Start is a compile-time error if
 * omitted here, matching `IS_FAILURE_STATUS`'s pattern above.
 */
export const CAN_START: Record<ActionButtonStatusKey, boolean> = {
  stopped: true,
  failed: true,
  disabled: true,
  blocked: false,
  degraded: false,
  running: false,
  not_started: false,
  starting: false,
  stopping: false,
  crashed: false,
  unknown: false,
} satisfies Record<ActionButtonStatusKey, boolean>;

/**
 * True for statuses from which "Stop" is a valid action. Degraded means "some instances still
 * running" — stop/reload remain meaningful recovery actions; start does not (nothing about a
 * degraded app implies a fully-stopped instance).
 */
export const CAN_STOP: Record<ActionButtonStatusKey, boolean> = {
  running: true,
  degraded: true,
  disabled: false,
  blocked: false,
  failed: false,
  stopped: false,
  not_started: false,
  starting: false,
  stopping: false,
  crashed: false,
  unknown: false,
} satisfies Record<ActionButtonStatusKey, boolean>;

/** Statuses that represent intentionally non-active apps (not failures).
 * Typed against `AppStatus | ResourceStatus | ShuttingDownStatus | UnknownStatus` (wider
 * than just the 3 contained values) so callers passing `appLiveStatus()`'s full return union —
 * which can legitimately hold any `ResourceStatus` value, or the app-detail page's "unknown"
 * placeholder — can query membership without a cast. */
export const INACTIVE_STATUSES: ReadonlySet<AppStatus | ResourceStatus | ShuttingDownStatus | UnknownStatus> = new Set<
  AppStatus | ResourceStatus | ShuttingDownStatus | UnknownStatus
>(["stopped", "disabled", "shutting_down"]);

/**
 * True for statuses that still have live instances worth reloading — a degraded app has some
 * failed instances but isn't fully down, so reload remains a meaningful recovery action.
 */
export function isReloadableStatus(status: AppStatus | ResourceStatus): boolean {
  return status === "running" || status === "degraded";
}

/** App and instance statuses that mean it's down with a failure. */
export const DOWN_STATUSES: ReadonlySet<string> = new Set(["failed", "crashed"]);
