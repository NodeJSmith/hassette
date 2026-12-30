/** What the Apps page says about each app: what needs a look, which run its row describes, and where it goes. */

import type { ApiWrite, AppGridEntry, AppRun } from "@/api/endpoints";
import type { components } from "@/api/generated-types";
import type { HeadlineTone } from "@/components/new-look/headline";
import type { LiveAppStatus } from "@/state/store";
import { appLiveStatus, appNeedsRestart, instanceLiveStatus, startFailure } from "@/utils/app-data";
import { appDetailPath, executionPath, handlerPath, urlKindFor } from "@/utils/app-routes";
import { type DayName, dayName } from "@/utils/day-time";
import { pluralize } from "@/utils/format";
import { DOWN_STATUSES, STATUS_WORDS } from "@/utils/status";

type HandlerRef = components["schemas"]["HandlerRef"];
type StatusRow = Parameters<typeof appNeedsRestart>[1];

export type AppsView = "action" | "recent";
export type AppsGroup =
  "Needs a look" | DayName | "Ran, but made no calls" | "Runs couldn't be read" | "No runs recorded" | "Not running";

export const GROUP_ORDER: readonly AppsGroup[] = [
  "Needs a look",
  "Today",
  "Yesterday",
  "Earlier",
  "Ran, but made no calls",
  "Runs couldn't be read",
  "No runs recorded",
  "Not running",
];

export type ProblemDetail =
  | { kind: "needs_restart"; instance: string | null; reason: string }
  | { kind: "blocked"; reason: string | null }
  | { kind: "not_started"; instance: string | null; errorType: string | null; message: string | null }
  | {
      kind: "failed_run";
      instance: string | null;
      handler: HandlerRef | null;
      errorType: string | null;
      message: string;
    }
  | { kind: "refused"; instance: string | null; handler: HandlerRef | null; call: ApiWrite };

export interface ProblemFlag {
  tone: "bad" | "warn";
  text: string;
}

/** Why an app needs a look. One row says it all: `detail` is the worst thing, `flags` names each thing. */
export interface Problem {
  tone: "bad" | "warn";
  flags: ProblemFlag[];
  detail: ProblemDetail;
  /** When the thing `detail` describes happened; `null` when that isn't recorded. */
  at: number | null;
  href: string;
}

export interface AppItem {
  appKey: string;
  name: string;
  className: string;
  problem: Problem | null;
  /** "3 runs failed": what went wrong in an app or instance that has since been stopped. */
  earlier: string[];
  /** Why the app isn't running, when it's stopped, disabled or not started. */
  stopped: { label: string; line: string } | null;
  running: boolean;
  /** The instances stopped while the app's others run; the app's own status still reads running. */
  idle: string[];
  /** Some activity couldn't be read, so a problem may be missing. */
  unchecked: boolean;
  newest: AppRun | null;
  action: AppRun | null;
  /** A run lookup failed, which isn't the same as the app having no such run. */
  newestUnknown: boolean;
  actionUnknown: boolean;
  instanceCount: number;
}

const NOT_RUNNING = ["stopped", "disabled", "not_started"] as const;

function isNotRunning(status: string): status is (typeof NOT_RUNNING)[number] {
  return NOT_RUNNING.some((candidate) => candidate === status);
}

function failureCount(activity: AppGridEntry["activity"]): number {
  const { stats, last_error: lookup } = activity;
  const counted = stats
    ? stats.total_errors + stats.total_timed_out + stats.total_job_errors + stats.total_job_timed_out
    : 0;
  // The parts are read separately, so the last error can show a failure the counts don't.
  return counted === 0 && lookup?.error ? 1 : counted;
}

/** The one instance to name, when the app has several and only one of them has the problem. */
function soleInstance(instanceCount: number, affected: ReadonlySet<string>): string | null {
  return instanceCount > 1 && affected.size === 1 ? [...affected][0] : null;
}

/** One thing wrong with an app: how it's flagged, what to say about it, and where to read more. */
interface Cause {
  flag: ProblemFlag;
  detail: ProblemDetail;
  at: number | null;
  href: string;
}

interface CauseContext {
  app: AppGridEntry["app"];
  /** The one instance to name, if there is one. */
  instance: string | null;
  /** The `?instance=` for a link: only an app with several instances needs it. */
  instanceQuery: (name: string | null | undefined) => string | null | undefined;
}

/** Why the app isn't up: it needs a restart, it's blocked, or it failed to start. */
function startCause(
  { app, instance }: CauseContext,
  live: LiveAppStatus,
  row: StatusRow,
  status: string,
  failedInstances: StatusRow["instances"],
): Cause | null {
  const cause = (text: string, detail: ProblemDetail): Cause => ({
    flag: { tone: "bad", text },
    detail,
    at: null,
    href: appDetailPath(app.app_key),
  });
  const restart = appNeedsRestart(live, row);
  if (restart.count > 0) {
    return cause("Needs restart", { kind: "needs_restart", instance, reason: restart.flag?.reason ?? "" });
  }
  if (status === "blocked") return cause("Blocked", { kind: "blocked", reason: app.block_reason ?? null });
  if (status !== "failed" && status !== "crashed" && failedInstances.length === 0) return null;
  const failed = failedInstances[0];
  return cause("Didn't start", { kind: "not_started", instance, ...startFailure(live, app, failed) });
}

function failureCause(
  { app, instance, instanceQuery }: CauseContext,
  activity: AppGridEntry["activity"],
): Cause | null {
  const failures = failureCount(activity);
  if (failures === 0) return null;
  const error = activity.last_error?.error ?? null;
  const handler = error?.handler ?? null;
  return {
    flag: { tone: "bad", text: `${pluralize(failures, "run")} failed` },
    detail: {
      kind: "failed_run",
      instance,
      handler,
      errorType: error?.error_type ?? null,
      message: error?.error_message ?? "",
    },
    at: error?.ts ?? null,
    href: handler
      ? handlerPath(app.app_key, urlKindFor(handler.kind), handler.id, {
          instance: instanceQuery(handler.instance_name),
        })
      : appDetailPath(app.app_key),
  };
}

function refusedCause(
  { app, instance, instanceQuery }: CauseContext,
  activity: AppGridEntry["activity"],
): Cause | null {
  const refused = activity.refused_calls;
  if (!refused?.latest) return null;
  const { call, handler } = refused.latest;
  return {
    flag: { tone: "warn", text: `${pluralize(refused.count, "call")} refused` },
    detail: { kind: "refused", instance, handler, call },
    at: call.sent_ts,
    href:
      handler && call.execution_id
        ? executionPath(app.app_key, urlKindFor(handler.kind), handler.id, call.execution_id, {
            instance: instanceQuery(handler.instance_name),
          })
        : appDetailPath(app.app_key),
  };
}

/** @param idle The instances that aren't running while the app's others are. */
function problemOf(
  { app, activity }: AppGridEntry,
  live: LiveAppStatus,
  status: string,
  idle: readonly string[],
): Pick<AppItem, "problem" | "earlier"> {
  const row = { app_key: app.app_key, status_revision: app.status_revision, instances: app.instances ?? [] };
  const failedInstances = row.instances.filter((inst) => DOWN_STATUSES.has(instanceLiveStatus(live, row, inst)));
  // What an app or instance did before it was stopped needs nobody's attention now.
  const isOver = (instances: readonly string[]) =>
    isNotRunning(status) || (instances.length > 0 && instances.every((name) => idle.includes(name)));
  const failedIn = activity.last_error?.failed_instances ?? [];
  const refusedIn = activity.refused_calls?.instances ?? [];
  const failuresOver = isOver(failedIn);
  const refusalsOver = isOver(refusedIn);
  const affected = new Set([
    ...failedInstances.map((inst) => inst.instance_name),
    ...(failuresOver ? [] : failedIn),
    ...(refusalsOver ? [] : refusedIn),
  ]);
  const context: CauseContext = {
    app,
    instance: soleInstance(row.instances.length, affected),
    instanceQuery: (name) => (row.instances.length > 1 ? name : null),
  };
  // Worst first: the row describes the first of the current ones and flags them all.
  const causes = [
    { cause: startCause(context, live, row, status, failedInstances), over: false },
    { cause: failureCause(context, activity), over: failuresOver },
    { cause: refusedCause(context, activity), over: refusalsOver },
  ].flatMap(({ cause, over }) => (cause ? [{ ...cause, over }] : []));
  const current = causes.filter((cause) => !cause.over);
  const earlier = causes.filter((cause) => cause.over).map((cause) => cause.flag.text);
  if (current.length === 0) return { problem: null, earlier };

  const [{ detail, at, href }] = current;
  const flags = current.map((cause) => cause.flag);
  const tone = flags.some((flag) => flag.tone === "bad") ? "bad" : "warn";
  return { problem: { tone, flags, detail, at, href }, earlier };
}

export function toAppItem(entry: AppGridEntry, live: LiveAppStatus): AppItem {
  const { app, activity } = entry;
  const status = appLiveStatus(live, {
    app_key: app.app_key,
    status_revision: app.status_revision,
    status: app.status,
  });
  let stopped: AppItem["stopped"] = null;
  if (isNotRunning(status)) {
    let line = "Stopped.";
    if (!app.enabled) line = "Turned off in the config.";
    else if (app.autostart === false) line = "Autostart is off.";
    stopped = { label: STATUS_WORDS[status], line };
  }
  const row = { app_key: app.app_key, status_revision: app.status_revision, instances: app.instances ?? [] };
  const states = row.instances
    .filter((instance) => instance.in_current_config !== false)
    .map((instance) => ({ name: instance.instance_name, status: instanceLiveStatus(live, row, instance) }));
  const idle = states.some((state) => state.status === "running")
    ? states.filter((state) => state.status === "stopped" || state.status === "not_started").map((state) => state.name)
    : [];
  return {
    idle,
    appKey: app.app_key,
    name: app.display_name,
    className: app.class_name,
    ...problemOf(entry, live, status, idle),
    stopped,
    running: status === "running",
    unchecked: activity.stats === null || activity.refused_calls === null,
    newest: activity.newest_run?.run ?? null,
    action: activity.last_action?.run ?? null,
    newestUnknown: !activity.newest_run,
    actionUnknown: !activity.last_action,
    instanceCount: app.instances?.length ?? 0,
  };
}

/** The run a row describes in the picked view. An app with no action shows its newest run in either. */
export function shownRun(item: AppItem, view: AppsView): AppRun | null {
  return view === "action" ? (item.action ?? item.newest) : item.newest;
}

/** Whether the run the view would describe couldn't be read, so its absence says nothing. */
export function runUnknown(item: AppItem, view: AppsView): boolean {
  return item.newestUnknown || (view === "action" && item.actionUnknown);
}

export function groupOf(item: AppItem, view: AppsView, nowMs: number): AppsGroup {
  if (item.problem) return "Needs a look";
  if (item.stopped) return "Not running";
  const run = shownRun(item, view);
  if (!run) return runUnknown(item, view) ? "Runs couldn't be read" : "No runs recorded";
  // With the last action unread, the app can't be said to have made no calls.
  if (view === "action" && !item.action && !item.actionUnknown) return "Ran, but made no calls";
  return dayName(run.execution.execution_start_ts, nowMs);
}

/** Newest run first; apps without one go by name. */
export function compareNewest(a: AppItem, b: AppItem, view: AppsView): number {
  const aStart = shownRun(a, view)?.execution.execution_start_ts ?? 0;
  const bStart = shownRun(b, view)?.execution.execution_start_ts ?? 0;
  return bStart - aStart || a.name.localeCompare(b.name);
}

/** Failures before refused calls, then newest first. */
export function compareProblems(a: AppItem, b: AppItem): number {
  const rank = (item: AppItem) => (item.problem?.tone === "bad" ? 0 : 1);
  return rank(a) - rank(b) || (b.problem?.at ?? 0) - (a.problem?.at ?? 0) || a.name.localeCompare(b.name);
}

/** Where an app's row goes: the run it describes, already open. */
export function runHref(item: AppItem, run: AppRun | null): string {
  if (!run) return appDetailPath(item.appKey);
  const { kind, id, instance_name: instanceName } = run.handler;
  const query = { instance: item.instanceCount > 1 ? instanceName : null };
  const executionId = run.execution.execution_id;
  return executionId
    ? executionPath(item.appKey, urlKindFor(kind), id, executionId, query)
    : handlerPath(item.appKey, urlKindFor(kind), id, query);
}

export interface HeadlineText {
  tone: HeadlineTone;
  title: string;
  detail: string;
}

/** @param range The time the failures and refused calls cover, such as "in the last 24 hours". */
export function headlineFor(items: readonly AppItem[], range: string): HeadlineText {
  if (items.length === 0) {
    return { tone: "good", title: "No apps are set up.", detail: "Apps you add to the config show up here." };
  }
  const problems = items.filter((item) => item.problem);
  const running = items.filter((item) => !item.problem && item.running).length;
  const stopped = items.filter((item) => !item.problem && item.stopped).length;
  const partly = items.filter((item) => !item.problem && item.idle.length > 0).length;
  const partlyNote = partly ? ` ${partly} ${partly === 1 ? "has" : "have"} a stopped instance.` : "";
  const stoppedNote = `${stopped ? ` ${stopped} ${stopped === 1 ? "is" : "are"} stopped.` : ""}${partlyNote}`;
  const earlier = items.filter((item) => item.earlier.length > 0).length;
  const earlierNote = earlier ? ` ${earlier} had failures or refused calls before being stopped.` : "";
  const unchecked = items.some((item) => item.unchecked);
  const uncheckedNote = " Some activity couldn't be read, so a failure or refused call may be missing.";
  const runningText = `${running} ${running === 1 ? "is" : "are"} running`;

  if (problems.length > 0) {
    let others = `Another ${runningText}, with no failures or refused calls ${range}.`;
    if (running === 0) others = "No other app is running.";
    else if (unchecked || earlier) others = `Another ${runningText}.`;
    return {
      tone: problems.some((item) => item.problem?.tone === "bad") ? "bad" : "warn",
      title: `${pluralize(problems.length, "app")} ${problems.length === 1 ? "needs" : "need"} a look.`,
      detail: `${others}${stoppedNote}${earlierNote}${unchecked ? uncheckedNote : ""}`,
    };
  }
  const apps = `${pluralize(running, "app")} ${running === 1 ? "is" : "are"} running`;
  if (unchecked) {
    return {
      tone: "warn",
      title: "Couldn't check every app.",
      detail: `${apps}.${stoppedNote}${earlierNote}${uncheckedNote}`,
    };
  }
  if (earlier) return { tone: "good", title: "No app needs a look.", detail: `${apps}.${stoppedNote}${earlierNote}` };
  return {
    tone: "good",
    title: `Nothing failed ${range}.`,
    detail: `${apps}, and Home Assistant refused no calls.${stoppedNote}`,
  };
}
