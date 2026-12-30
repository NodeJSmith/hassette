/** Whether the app, or the picked instance, is up: the header's line, and the headline when it isn't. */

import type { AppManifest, TimelineEntry } from "@/api/endpoints";
import type { LiveAppStatus } from "@/state/store";
import { appLiveStatus, appNeedsRestart, instanceLiveError, instanceLiveStatus } from "@/utils/app-data";
import { clockTime, dayAtTime } from "@/utils/day-time";
import { DOWN_STATUSES } from "@/utils/status";

import type { NotWorking } from "./app-detail-model";

const STATUS_WORDS: Record<string, string> = {
  running: "Running",
  starting: "Starting",
  stopping: "Stopping",
  stopped: "Stopped",
  not_started: "Not started",
  disabled: "Turned off in the config",
  blocked: "Blocked",
  failed: "Failed",
  crashed: "Crashed",
  degraded: "Partly running",
};

export function appState(manifest: AppManifest, instanceName: string | undefined, live: LiveAppStatus) {
  const row = {
    app_key: manifest.app_key,
    status_revision: manifest.status_revision,
    instances: manifest.instances ?? [],
  };
  const instances = row.instances.filter(
    (instance) => instanceName === undefined || instance.instance_name === instanceName,
  );
  // A single-instance app's instance is the app, so its status is the fresher of the two.
  const sole = instanceName !== undefined || row.instances.length === 1 ? instances[0] : undefined;
  const status = sole ? instanceLiveStatus(live, row, sole) : appLiveStatus(live, { ...row, status: manifest.status });
  const down = instances.filter((instance) => DOWN_STATUSES.has(instanceLiveStatus(live, row, instance)));
  // A blocked app's instances read "stopped", so being blocked is asked of the app as a whole.
  const blocked = appLiveStatus(live, { ...row, status: manifest.status }) === "blocked";
  return { row, instances, status: blocked ? "blocked" : status, down };
}

export type AppState = ReturnType<typeof appState>;

/** What the headline says when the app, or some of it, isn't up and can't get there by itself. */
export function notWorkingOf(manifest: AppManifest, state: AppState, live: LiveAppStatus): NotWorking | null {
  const { row, instances, down } = state;
  const restart = appNeedsRestart(live, { ...row, instances });
  if (restart.count > 0) return { title: "It needs a Hassette restart.", message: restart.flag?.reason ?? null };
  if (state.status === "blocked") return { title: "It's blocked.", message: manifest.block_reason ?? null };
  if (down.length === 0 && !DOWN_STATUSES.has(state.status)) return null;
  const [first] = down;
  const message = (first && instanceLiveError(live, row, first)) ?? manifest.error_message ?? null;
  if (down.length === 0 || down.length === instances.length) return { title: "It didn't start.", message };
  return { title: `${down.map((instance) => instance.instance_name).join(", ")} didn't start.`, message };
}

/** Why an app that isn't broken isn't running. */
export function stoppedReason(manifest: AppManifest, state: AppState): string | null {
  if (!manifest.enabled) return "It's turned off in the config.";
  if (state.status !== "stopped" && state.status !== "not_started") return null;
  return manifest.autostart === false ? "It isn't running: autostart is off." : "It's stopped.";
}

/** "Running since today at 3:12 AM", from the latest start on record among the instances shown. */
export function statusText(
  manifest: AppManifest,
  state: AppState,
  changes: readonly TimelineEntry[],
  nowMs: number,
): string {
  if (manifest.in_current_config === false) return "Not in the config";
  const words = STATUS_WORDS[state.status] ?? state.status;
  if (state.status !== "running") return words;
  const names = new Set(state.instances.map((instance) => instance.instance_name));
  const started = changes.find(
    (entry) => entry.type === "app" && entry.to_status === "running" && names.has(entry.instance_name),
  );
  return started ? `${words} since ${dayAtTime(started.ts, nowMs, clockTime(started.ts))}` : words;
}
