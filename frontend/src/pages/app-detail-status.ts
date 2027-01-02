/** Whether the app, or the picked instance, is up: the header's line, and the headline when it isn't. */

import type { AppManifest, TimelineEntry } from "@/api/endpoints";
import type { LiveAppStatus } from "@/state/store";
import {
  appLiveStatus,
  appNeedsRestart,
  instanceLiveStatus,
  isLeftOut,
  LEFT_OUT,
  startFailure,
} from "@/utils/app-data";
import { clockTime, dayAtTime } from "@/utils/day-time";
import { nameList } from "@/utils/format";
import { instanceStates, stateSentence } from "@/utils/instances";
import { sentenceText } from "@/utils/run-description";
import { DOWN_STATUSES, STATUS_WORDS } from "@/utils/status";

import type { NotWorking } from "./app-detail-model";
import { NOT_RUNNING } from "./apps-model";

/** The header's words, which say where a disabled app was turned off. */
const HEADER_WORDS: Record<string, string> = { ...STATUS_WORDS, disabled: "Turned off in the config" };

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
  const all = instanceStates(manifest, live);
  return { row, instances, status: blocked ? "blocked" : status, down, all };
}

export type AppState = ReturnType<typeof appState>;

/** What the headline says when the app, or some of it, isn't up and can't get there by itself. */
export function notWorkingOf(manifest: AppManifest, state: AppState, live: LiveAppStatus): NotWorking | null {
  const { row, instances, down } = state;
  const restart = appNeedsRestart(live, { ...row, instances });
  if (restart.count > 0) return { title: "Needs a Hassette restart.", message: restart.flag?.reason ?? null };
  if (state.status === "blocked" && !isLeftOut(manifest.block_reason)) {
    return { title: "Blocked.", message: manifest.block_reason ?? null };
  }
  if (down.length === 0 && !DOWN_STATUSES.has(state.status)) return null;
  const title =
    down.length === 0 || down.length === instances.length
      ? "Didn't start."
      : `${nameList(down.map((instance) => instance.instance_name))} didn't start.`;
  return { title, ...startFailure(live, manifest, down[0]) };
}

/** Why an app that isn't broken isn't running. */
export function stoppedReason(manifest: AppManifest, state: AppState): string | null {
  if (state.status === "blocked" && isLeftOut(manifest.block_reason)) return `${sentenceText(LEFT_OUT)}.`;
  if (!NOT_RUNNING.has(state.status)) return null;
  if (!manifest.enabled) return "Turned off in the config.";
  return manifest.autostart === false ? "Not running: autostart is off." : "Stopped.";
}

/** "Running since today at 3:12 AM", from the latest start on record among the instances shown. */
export function statusText(
  manifest: AppManifest,
  state: AppState,
  changes: readonly TimelineEntry[],
  nowMs: number,
): string {
  if (manifest.in_current_config === false) return "Not in the config";
  const words = HEADER_WORDS[state.status] ?? state.status;
  const names = state.instances.map((instance) => instance.instance_name);
  if (names.length > 1) return severalText(manifest, state, changes, nowMs);
  if (state.status !== "running") return words;
  return `${words}${since(names, changes, nowMs)}`;
}

/** " since today at 3:12 AM": when the last of them to start did, or nothing unless each one's start is on record. */
function since(names: readonly string[], changes: readonly TimelineEntry[], nowMs: number): string {
  // Newest first, so the first match is each one's latest start.
  const starts = names.map((name) =>
    changes.find((entry) => entry.type === "app" && entry.to_status === "running" && entry.instance_name === name),
  );
  const times = starts.flatMap((entry) => (entry ? [entry.ts] : []));
  if (times.length === 0 || times.length < names.length) return "";
  const last = Math.max(...times);
  return ` since ${dayAtTime(last, nowMs, clockTime(last))}`;
}

/** Several instances at once: how many run, and what the others are doing. */
function severalText(manifest: AppManifest, state: AppState, changes: readonly TimelineEntry[], nowMs: number): string {
  if (state.status === "blocked") return HEADER_WORDS.blocked;
  const running = state.all.filter((instance) => instance.status === "running" && !instance.needsRestart);
  const off = manifest.enabled ? "" : ` ${HEADER_WORDS.disabled}.`;
  if (running.length === state.all.length) {
    const names = running.map((instance) => instance.name);
    return `All ${running.length} running${since(names, changes, nowMs)}${off && `.${off}`}`;
  }
  const others = state.all.filter((instance) => !running.includes(instance)).map(stateSentence);
  return `${running.length} of ${state.all.length} running. ${others.join(" ")}${off}`;
}
