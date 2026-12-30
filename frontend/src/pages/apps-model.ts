/** What the Apps page says about each app: what needs a look, which run its row describes, and where it goes. */

import type { ApiWrite, AppGridEntry, AppRun } from "@/api/endpoints";
import type { components } from "@/api/generated-types";
import type { HeadlineTone } from "@/components/new-look/headline";
import type { LiveAppStatus } from "@/state/store";
import { appLiveStatus, appNeedsRestart, instanceLiveError, instanceLiveStatus } from "@/utils/app-data";
import { appDetailPath, executionPath, handlerPath, urlKindFor } from "@/utils/app-routes";
import { type DayName, dayName } from "@/utils/day-time";
import { pluralize } from "@/utils/format";

type HandlerRef = components["schemas"]["HandlerRef"];

export type AppsView = "action" | "recent";
export type AppsGroup = "Needs a look" | DayName | "Ran, but made no calls" | "No runs recorded" | "Not running";

export const GROUP_ORDER: readonly AppsGroup[] = [
  "Needs a look",
  "Today",
  "Yesterday",
  "Earlier",
  "Ran, but made no calls",
  "No runs recorded",
  "Not running",
];

export type ProblemDetail =
  | { kind: "needs_restart"; instance: string | null; reason: string }
  | { kind: "blocked"; reason: string | null }
  | { kind: "not_started"; instance: string | null; message: string | null }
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
  /** Why the app isn't running, when it's stopped, disabled or not started. */
  stopped: { label: string; line: string } | null;
  running: boolean;
  /** Some activity couldn't be read, so a problem may be missing. */
  unchecked: boolean;
  newest: AppRun | null;
  action: AppRun | null;
  /** The runs couldn't be read, which isn't the same as there being none. */
  runsUnknown: boolean;
  instanceCount: number;
}

const NOT_RUNNING = {
  stopped: "Stopped",
  disabled: "Disabled",
  not_started: "Not started",
} as const;

function isNotRunning(status: string): status is keyof typeof NOT_RUNNING {
  return status in NOT_RUNNING;
}

function failureCount(activity: AppGridEntry["activity"]): number {
  const { stats, last_error: lastError } = activity;
  const counted = stats
    ? stats.total_errors + stats.total_timed_out + stats.total_job_errors + stats.total_job_timed_out
    : 0;
  // The parts are read separately, so the last error can show a failure the counts don't.
  return counted === 0 && lastError?.error ? 1 : counted;
}

/** The one instance to name, when the app has several and only one of them has the problem. */
function soleInstance(instanceCount: number, affected: ReadonlySet<string>): string | null {
  return instanceCount > 1 && affected.size === 1 ? [...affected][0] : null;
}

function problemOf({ app, activity }: AppGridEntry, live: LiveAppStatus, status: string): Problem | null {
  const row = {
    app_key: app.app_key,
    status_revision: app.status_revision,
    instances: app.instances ?? [],
  };
  const failedInstances = row.instances.filter((inst) =>
    ["failed", "crashed"].includes(instanceLiveStatus(live, row, inst)),
  );
  const restart = appNeedsRestart(live, row);
  const failures = failureCount(activity);
  const refused = activity.refused_calls;
  const lastError = activity.last_error?.error ?? null;
  const affected = new Set([
    ...failedInstances.map((inst) => inst.instance_name),
    ...(activity.last_error?.failed_instances ?? []),
    ...(refused?.instances ?? []),
  ]);
  const instance = soleInstance(row.instances.length, affected);

  const flags: ProblemFlag[] = [];
  let detail: ProblemDetail | null = null;
  let at: number | null = null;
  let href = appDetailPath(app.app_key);
  const instanceQuery = (name: string | null | undefined) => (row.instances.length > 1 ? name : null);

  const failedToStart = status === "failed" || status === "crashed" || failedInstances.length > 0;
  if (restart.count > 0) {
    flags.push({ tone: "bad", text: "Needs restart" });
    detail = { kind: "needs_restart", instance, reason: restart.flag?.reason ?? "" };
  } else if (status === "blocked") {
    flags.push({ tone: "bad", text: "Blocked" });
    detail = { kind: "blocked", reason: app.block_reason ?? null };
  } else if (failedToStart) {
    flags.push({ tone: "bad", text: "Didn't start" });
    const failed = failedInstances[0];
    const message = (failed && instanceLiveError(live, row, failed)) ?? app.error_message ?? null;
    detail = { kind: "not_started", instance, message };
  }

  if (failures > 0) {
    flags.push({ tone: "bad", text: `${pluralize(failures, "run")} failed` });
    if (!detail) {
      const handler = lastError?.handler ?? null;
      detail = {
        kind: "failed_run",
        instance,
        handler,
        errorType: lastError?.error_type ?? null,
        message: lastError?.error_message ?? "",
      };
      at = lastError?.ts ?? null;
      if (handler) {
        href = handlerPath(app.app_key, urlKindFor(handler.kind), handler.id, {
          instance: instanceQuery(handler.instance_name),
        });
      }
    }
  }

  if (refused && refused.count > 0 && refused.latest) {
    flags.push({ tone: "warn", text: `${pluralize(refused.count, "call")} refused` });
    if (!detail) {
      const { call, handler } = refused.latest;
      detail = { kind: "refused", instance, handler, call };
      at = call.sent_ts;
      if (handler && call.execution_id) {
        href = executionPath(app.app_key, urlKindFor(handler.kind), handler.id, call.execution_id, {
          instance: instanceQuery(handler.instance_name),
        });
      }
    }
  }

  if (!detail) return null;
  return { tone: flags.some((flag) => flag.tone === "bad") ? "bad" : "warn", flags, detail, at, href };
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
    stopped = { label: NOT_RUNNING[status], line };
  }
  return {
    appKey: app.app_key,
    name: app.display_name,
    className: app.class_name,
    problem: problemOf(entry, live, status),
    stopped,
    running: status === "running",
    unchecked: activity.stats === null || activity.refused_calls === null,
    newest: activity.newest_run?.run ?? null,
    action: activity.last_action?.run ?? null,
    runsUnknown: !activity.newest_run && !activity.last_action,
    instanceCount: app.instances?.length ?? 0,
  };
}

/** The run a row describes in the picked view. An app with no action shows its newest run in either. */
export function shownRun(item: AppItem, view: AppsView): AppRun | null {
  return view === "action" ? (item.action ?? item.newest) : item.newest;
}

export function groupOf(item: AppItem, view: AppsView, nowMs: number): AppsGroup {
  if (item.stopped) return "Not running";
  const run = shownRun(item, view);
  if (!run) return "No runs recorded";
  if (view === "action" && !item.action) return "Ran, but made no calls";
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
  const stoppedNote = stopped ? ` ${stopped} ${stopped === 1 ? "is" : "are"} stopped.` : "";
  const unchecked = items.some((item) => item.unchecked);
  const uncheckedNote = " Some activity couldn't be read, so a failure or refused call may be missing.";
  const runningText = `${running} ${running === 1 ? "is" : "are"} running`;

  if (problems.length > 0) {
    const others = unchecked
      ? `Another ${runningText}.`
      : `Another ${runningText}, with no failures or refused calls ${range}.`;
    return {
      tone: problems.some((item) => item.problem?.tone === "bad") ? "bad" : "warn",
      title: `${pluralize(problems.length, "app")} ${problems.length === 1 ? "needs" : "need"} a look.`,
      detail: `${others}${stoppedNote}${unchecked ? uncheckedNote : ""}`,
    };
  }
  const apps = `${pluralize(running, "app")} ${running === 1 ? "is" : "are"} running`;
  if (unchecked) {
    return { tone: "warn", title: "Couldn't check every app.", detail: `${apps}.${stoppedNote}${uncheckedNote}` };
  }
  return {
    tone: "good",
    title: `Nothing failed ${range}.`,
    detail: `${apps}, and Home Assistant refused no calls.${stoppedNote}`,
  };
}
