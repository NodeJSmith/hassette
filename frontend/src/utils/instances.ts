/** What each instance of an app is doing, and which actions that leaves for the app's header. */

import type { ActionResponse, AppManifest, ResourceStatus } from "@/api/endpoints";
import type { LiveAppStatus } from "@/state/store";

import { appNeedsRestart, instanceLiveStatus } from "./app-data";
import { nameList } from "./format";
import { type ActionButtonStatusKey, CAN_START, CAN_STOP, isReloadableStatus, STATUS_WORDS } from "./status";

export interface InstanceState {
  name: string;
  status: ResourceStatus;
  /** A teardown left work running, so only a Hassette restart brings it back. */
  needsRestart: boolean;
  /** False for one still tracked after its block left the config, which can only be stopped. */
  inConfig: boolean;
}

export function instanceStates(manifest: AppManifest, live: LiveAppStatus): InstanceState[] {
  const row = {
    app_key: manifest.app_key,
    status_revision: manifest.status_revision,
    instances: manifest.instances ?? [],
  };
  return row.instances.map((instance) => ({
    name: instance.instance_name,
    status: instanceLiveStatus(live, row, instance),
    needsRestart: appNeedsRestart(live, { ...row, instances: [instance] }).count > 0,
    inConfig: instance.in_current_config !== false,
  }));
}

/** One word or two for an instance that isn't running, for a list of instances. `null` while it's running. */
export function shortState({ status, needsRestart }: InstanceState): string | null {
  if (needsRestart) return "needs restart";
  if (status === "running") return null;
  return STATUS_WORDS[status].toLowerCase();
}

const STATE_PHRASES: Partial<Record<ResourceStatus, string>> = {
  stopped: "is stopped",
  not_started: "hasn't started",
  starting: "is starting",
  stopping: "is stopping",
  failed: "failed",
  crashed: "crashed",
};

/** "kitchen is stopped." for an instance that isn't running. */
export function stateSentence(state: InstanceState): string {
  const phrase = state.needsRestart
    ? "needs a Hassette restart"
    : (STATE_PHRASES[state.status] ?? `is ${state.status}`);
  return `${state.name} ${phrase}.`;
}

export type ActionName = ActionResponse["action"];

export interface ActionConfirm {
  title: string;
  body: string;
}

export interface PlannedAction {
  action: ActionName;
  label: string;
  ariaLabel: string;
  /** Set when only this instance is acted on. */
  instance?: string;
  /** Asked before the action runs. */
  confirm?: ActionConfirm;
}

export interface ActionPlanInput {
  appKey: string;
  instances: readonly InstanceState[];
  /** The picked instance; `undefined` for the whole app. */
  picked: string | undefined;
  /** The app's own status, or its single instance's. */
  status: ActionButtonStatusKey;
  /** The app has more than one instance. */
  several: boolean;
  blocked: boolean;
  /** The app left the config. */
  removed: boolean;
}

const VERBS: Record<ActionName, string> = { start: "Start", reload: "Reload", stop: "Stop" };

function stopQuestion(subject: string, appKey: string): ActionConfirm {
  return {
    title: `Stop ${subject}?`,
    body: `Stop ${subject} of '${appKey}'? It will stop processing events until restarted.`,
  };
}

/** A single-instance app, where the word "instance" would only confuse. */
function appActions({ appKey, instances, status, blocked }: ActionPlanInput): PlannedAction[] {
  const flagged = instances.some((instance) => instance.needsRestart);
  const offered: ActionName[] = [];
  if (CAN_START[status] && !blocked && !flagged) offered.push("start");
  if (status !== "unknown" && isReloadableStatus(status)) offered.push("reload");
  if (CAN_STOP[status]) offered.push("stop");
  return offered.map((action) => ({
    action,
    label: VERBS[action],
    ariaLabel: `${VERBS[action]} app`,
    confirm:
      action === "stop"
        ? { title: "Stop app?", body: `Stop '${appKey}'? It will stop processing events until restarted.` }
        : undefined,
  }));
}

function oneInstanceActions(instance: InstanceState, { appKey, blocked, removed }: ActionPlanInput): PlannedAction[] {
  const loadable = instance.inConfig && !removed;
  const offered: ActionName[] = [];
  if (loadable && !blocked && !instance.needsRestart && CAN_START[instance.status]) offered.push("start");
  if (loadable && isReloadableStatus(instance.status)) offered.push("reload");
  if (CAN_STOP[instance.status]) offered.push("stop");
  return offered.map((action) => ({
    action,
    label: VERBS[action],
    ariaLabel: `${VERBS[action]} instance '${instance.name}'`,
    instance: instance.name,
    confirm: action === "stop" ? stopQuestion(`instance '${instance.name}'`, appKey) : undefined,
  }));
}

/** The app's Reload, naming only what it will reload. One instance is asked for by name, as Start does. */
function reloadAction(reloadable: readonly string[], total: number, whole: string): PlannedAction {
  if (reloadable.length === total) {
    return { action: "reload", label: `Reload all ${total}`, ariaLabel: `Reload ${whole}` };
  }
  const [first] = reloadable;
  const only = reloadable.length === 1 ? first : undefined;
  return {
    action: "reload",
    label: only ? `Reload ${only}` : `Reload ${reloadable.length} not stopped`,
    ariaLabel: `Reload ${nameList(reloadable)}`,
    instance: only,
  };
}

/** Every instance at once, with the scope said on each button and in each question. */
function allInstanceActions({ appKey, instances, status, blocked }: ActionPlanInput): PlannedAction[] {
  const configured = instances.filter((instance) => instance.inConfig);
  const total = configured.length;
  const whole = `all ${total} instances of ${appKey}`;
  const running = instances.filter((instance) => instance.status === "running").map((instance) => instance.name);
  const startable = configured.filter((i) => !blocked && !i.needsRestart && CAN_START[i.status]).map((i) => i.name);
  // A reload leaves what was stopped on purpose, and refuses what needs a restart.
  const reloadable = configured.filter((i) => !i.needsRestart && i.status !== "stopped").map((i) => i.name);
  const actions: PlannedAction[] = [];

  if (startable.length > 0) {
    const [first] = startable;
    let label = `Start ${startable.length} not running`;
    if (startable.length === total) label = `Start all ${total}`;
    else if (startable.length === 1) label = `Start ${first}`;
    // The app's Start leaves running instances alone; one instance is asked for by name.
    const only = startable.length === 1 ? first : undefined;
    actions.push({
      action: "start",
      label,
      ariaLabel: `Start ${nameList(startable)}`,
      instance: only,
    });
  }
  // One still starting is live too: a degraded app with no instance running yet can still be stopped or reloaded.
  const live = instances.filter((i) => i.status === "running" || i.status === "starting").map((i) => i.name);
  if (running.length > 0 || status === "degraded") {
    if (!blocked && reloadable.length > 0) actions.push(reloadAction(reloadable, total, whole));
    const idle = configured.filter((i) => !live.includes(i.name)).map((i) => i.name);
    const already = idle.length > 0 ? ` ${nameList(idle)} ${idle.length === 1 ? "isn't" : "aren't"} running.` : "";
    actions.push({
      action: "stop",
      label: `Stop all ${total}`,
      ariaLabel: `Stop ${whole}`,
      confirm: {
        title: `Stop ${whole}?`,
        body: `Stops ${nameList(live)}.${already} Stopped instances stay stopped until started.`,
      },
    });
  }
  return actions;
}

export function planActions(input: ActionPlanInput): PlannedAction[] {
  const { instances, picked, several, removed } = input;
  if (picked !== undefined && (several || removed)) {
    const instance = instances.find((candidate) => candidate.name === picked);
    return instance ? oneInstanceActions(instance, input) : [];
  }
  // A removed app has no app-wide actions: the server has no config to start or reload it from.
  if (removed) return [];
  return several ? allInstanceActions(input) : appActions(input);
}
