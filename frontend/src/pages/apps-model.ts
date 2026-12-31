/** What the Apps page says about each app and instance: its status, what's wrong with it, and what it did last. */

import type { ApiWrite, AppActivity, AppGridEntry, AppRun, TimelineResponse } from "@/api/endpoints";
import type { components } from "@/api/generated-types";
import type { HeadlineTone } from "@/components/new-look/headline";
import type { LiveAppStatus } from "@/state/store";
import { appLiveStatus, appNeedsRestart, instanceLiveStatus, isLeftOut, startFailure } from "@/utils/app-data";
import { appDetailPath, executionPath, handlerPath, urlKindFor } from "@/utils/app-routes";
import { pluralize } from "@/utils/format";
import { DOWN_STATUSES, STATUS_WORDS } from "@/utils/status";

type HandlerRef = components["schemas"]["HandlerRef"];
type LastError = components["schemas"]["LastError"];
type RefusedCall = components["schemas"]["RefusedCall"];
type AppRunResult = components["schemas"]["AppRunResult"];
type AppSummary = AppGridEntry["app"];
type AppInstance = NonNullable<AppSummary["instances"]>[number];
type Status = keyof typeof STATUS_WORDS;

/** What the Status dropdown filters by, worst first, which is also the order it sorts by. */
export const APP_STATES = ["problems", "running", "stopped"] as const;
export type AppState = (typeof APP_STATES)[number];
export type AppsSort = "name" | "status";

export type ProblemDetail =
  | { kind: "needs_restart"; reason: string }
  | { kind: "blocked"; reason: string | null }
  | { kind: "not_started"; errorType: string | null; message: string | null }
  | { kind: "failed_run"; handler: HandlerRef | null; errorType: string | null; message: string }
  | { kind: "refused"; handler: HandlerRef | null; call: ApiWrite };

export interface ProblemFlag {
  tone: "bad" | "warn";
  text: string;
}

/** What's wrong on one line: `detail` is the worst thing, `flags` names each thing. */
export interface Problem {
  tone: "bad" | "warn";
  flags: ProblemFlag[];
  detail: ProblemDetail;
  /** When the thing `detail` describes happened; `null` when that isn't recorded. */
  at: number | null;
  href: string;
}

/** One line of the table: an app, or one instance of an app that has several. */
export interface AppLine {
  /** `null` on an app's own line. */
  instance: string | null;
  state: AppState;
  /** "Running", or "1 of 2 running" for an app with several instances. */
  label: string;
  problem: Problem | null;
  /** `only_apps` or `--app` names the apps to run, and this isn't one of them. */
  leftOut: boolean;
  /** "3 runs failed": what went wrong before the app or instance was stopped. */
  earlier: string[];
  /** The latest run that made a call or failed, else the latest of any kind. */
  run: AppRun | null;
  /** The lookup behind `run` failed, so what it says isn't known to be the last action. */
  runUnknown: boolean;
  href: string;
}

export interface AppItem {
  appKey: string;
  name: string;
  className: string;
  /** Every instance's name, for the search: an app with just one doesn't show it. */
  instanceNames: string[];
  line: AppLine;
  /** A line for each instance, when the app has several. */
  instances: AppLine[];
  /** Some activity couldn't be read, so a problem may be missing. */
  unchecked: boolean;
}

export const NOT_RUNNING: ReadonlySet<Status> = new Set(["stopped", "disabled", "not_started"]);

/** One thing wrong: how it's flagged, what to say about it, and where to read more. */
interface Cause {
  flag: ProblemFlag;
  detail: ProblemDetail;
  at: number | null;
  href: string;
}

/** Failures and refused calls, for one line. */
interface Trouble {
  /** The latest failure of each instance that had one, newest first. */
  errors: LastError[];
  /** How many runs failed. */
  failures: number;
  /** The latest refused call of each instance that made one, newest first. */
  refused: RefusedCall[];
}

function startProblem(app: AppSummary, text: string, detail: ProblemDetail, instance: string | null): Cause {
  return { flag: { tone: "bad", text }, detail, at: null, href: appDetailPath(app.app_key, undefined, { instance }) };
}

/** Why one instance isn't up, or the app when it lists none: it needs a restart or it failed to start. */
function startCause(
  app: AppSummary,
  live: LiveAppStatus,
  instance: AppInstance | undefined,
  status: Status,
  /** The instance its link picks. */
  linkInstance: string | null,
): Cause | null {
  const restart = appNeedsRestart(live, { ...app, instances: instance ? [instance] : [] });
  if (restart.count > 0) {
    return startProblem(
      app,
      "Needs restart",
      { kind: "needs_restart", reason: restart.flag?.reason ?? "" },
      linkInstance,
    );
  }
  if (!DOWN_STATUSES.has(status)) return null;
  return startProblem(app, "Didn't start", { kind: "not_started", ...startFailure(live, app, instance) }, linkInstance);
}

/** Why the app as a whole is blocked, unless it was left out on purpose. */
function blockedCause(app: AppSummary, status: Status): Cause | null {
  if (status !== "blocked" || isLeftOut(app.block_reason)) return null;
  return startProblem(app, "Blocked", { kind: "blocked", reason: app.block_reason ?? null }, null);
}

function failureCause(app: AppSummary, { errors, failures }: Trouble, isInstanceLine: boolean): Cause | null {
  if (failures === 0) return null;
  const error = errors.length > 0 ? errors[0] : null;
  const handler = error?.handler ?? null;
  return {
    flag: { tone: "bad", text: `${pluralize(failures, "run")} failed` },
    detail: {
      kind: "failed_run",
      handler,
      errorType: error?.error_type ?? null,
      message: error?.error_message ?? "",
    },
    at: error?.ts ?? null,
    href: handler
      ? handlerPath(app.app_key, urlKindFor(handler.kind), handler.id, {
          instance: isInstanceLine ? handler.instance_name : null,
        })
      : appDetailPath(app.app_key),
  };
}

function refusedCause(app: AppSummary, { refused }: Trouble, isInstanceLine: boolean): Cause | null {
  if (refused.length === 0) return null;
  const [{ call, handler }] = refused;
  const count = refused.reduce((total, entry) => total + (entry.count ?? 1), 0);
  return {
    flag: { tone: "warn", text: `${pluralize(count, "call")} refused` },
    detail: { kind: "refused", handler, call },
    at: call.sent_ts,
    href:
      handler && call.execution_id
        ? executionPath(app.app_key, urlKindFor(handler.kind), handler.id, call.execution_id, {
            instance: isInstanceLine ? handler.instance_name : null,
          })
        : appDetailPath(app.app_key, undefined, { instance: isInstanceLine ? call.instance_name : null }),
  };
}

function problemFrom(causes: readonly Cause[]): Problem | null {
  if (causes.length === 0) return null;
  // Worst first: the line describes the first and flags them all.
  const [{ detail, at, href }] = causes;
  const flags = causes.map((cause) => cause.flag);
  return { tone: flags.some((flag) => flag.tone === "bad") ? "bad" : "warn", flags, detail, at, href };
}

/** Everything that went wrong in the time range, for the whole app. */
function troubleIn({ stats, last_error: lookup, refused_calls: refused }: AppActivity): Trouble {
  const errors = lookup?.error ? [lookup.error, ...lookup.other_instances] : [];
  const counted = stats
    ? stats.total_errors + stats.total_timed_out + stats.total_job_errors + stats.total_job_timed_out
    : 0;
  return {
    errors,
    // The parts are read separately. The counts are all there is when the errors couldn't be read.
    failures: errors.length > 0 ? failuresOf(errors) : counted,
    refused: refused?.latest ? [refused.latest, ...refused.other_instances] : [],
  };
}

function failuresOf(errors: readonly LastError[]): number {
  return errors.reduce((total, error) => total + (error.failure_count ?? 1), 0);
}

function runsIn(result: AppRunResult | null | undefined): AppRun[] {
  return result?.run ? [result.run, ...result.other_instances] : [];
}

function runHref(appKey: string, run: AppRun, isInstanceLine: boolean): string {
  const { kind, id, instance_name: instanceName } = run.handler;
  const query = { instance: isInstanceLine ? instanceName : null };
  const executionId = run.execution.execution_id;
  return executionId
    ? executionPath(appKey, urlKindFor(kind), id, executionId, query)
    : handlerPath(appKey, urlKindFor(kind), id, query);
}

interface LineInput {
  app: AppSummary;
  activity: AppActivity;
  status: Status;
  /** Named when the app has several, and the line is this one's. */
  instance: string | null;
  start: Cause | null;
  trouble: Trouble;
}

function lineFor({ app, activity, status, instance, start, trouble }: LineInput): AppLine {
  const isInstanceLine = instance !== null;
  const during = [failureCause(app, trouble, isInstanceLine), refusedCause(app, trouble, isInstanceLine)].filter(
    (cause) => cause !== null,
  );
  // What an app or instance did before it was stopped needs nobody's attention now.
  // Its label still says "Blocked", but someone chose that, so it counts as stopped.
  const leftOut = status === "blocked" && isLeftOut(app.block_reason);
  const stopped = (leftOut || NOT_RUNNING.has(status)) && start === null;
  const problem = stopped ? null : problemFrom([...(start ? [start] : []), ...during]);
  const ownRun = (runs: AppRun[]) =>
    (isInstanceLine ? runs.find((run) => run.handler.instance_name === instance) : runs[0]) ?? null;
  const run = ownRun(runsIn(activity.last_action)) ?? ownRun(runsIn(activity.newest_run));
  let state: AppState = stopped ? "stopped" : "running";
  if (problem) state = "problems";
  let href = appDetailPath(app.app_key, undefined, { instance });
  if (problem) href = problem.href;
  else if (run && !stopped) href = runHref(app.app_key, run, isInstanceLine);
  return {
    instance,
    state,
    label: STATUS_WORDS[status],
    problem,
    leftOut: leftOut && stopped,
    earlier: stopped ? during.map((cause) => cause.flag.text) : [],
    run,
    runUnknown: !activity.last_action || (!run && !activity.newest_run),
    href,
  };
}

export function toAppItem({ app, activity }: AppGridEntry, live: LiveAppStatus): AppItem {
  const instances = app.instances ?? [];
  const statusOf = (instance: AppInstance) => instanceLiveStatus(live, app, instance);
  const status: Status = appLiveStatus(live, app);
  const trouble = troubleIn(activity);
  const base = {
    appKey: app.app_key,
    name: app.display_name,
    className: app.class_name,
    instanceNames: instances.map((instance) => instance.instance_name),
    unchecked: activity.stats === null || activity.refused_calls === null,
  };

  if (instances.length <= 1) {
    const [only]: (AppInstance | undefined)[] = instances;
    const start = blockedCause(app, status) ?? startCause(app, live, only, status, null);
    return { ...base, line: lineFor({ app, activity, status, instance: null, start, trouble }), instances: [] };
  }

  const lines = instances.map((instance) => {
    const name = instance.instance_name;
    const errors = trouble.errors.filter((error) => error.handler?.instance_name === name);
    return lineFor({
      app,
      activity,
      status: statusOf(instance),
      instance: name,
      start: startCause(app, live, instance, statusOf(instance), name),
      trouble: {
        errors,
        failures: failuresOf(errors),
        refused: trouble.refused.filter((entry) => entry.call.instance_name === name),
      },
    });
  });
  const running = instances.filter((instance) => statusOf(instance) === "running").length;
  return { ...base, line: severalLine({ app, activity, status, trouble }, lines, running), instances: lines };
}

/** The app's own line above its instances: how many run, and any problem that's none of theirs. */
function severalLine(
  { app, activity, status, trouble }: Pick<LineInput, "app" | "activity" | "status" | "trouble">,
  lines: readonly AppLine[],
  running: number,
): AppLine {
  const names = new Set(lines.map((line) => line.instance));
  // Recorded by an instance since renamed or removed, or not tied to one.
  const errors = trouble.errors.filter((error) => !names.has(error.handler?.instance_name ?? null));
  let start = blockedCause(app, status);
  if (!start && DOWN_STATUSES.has(status) && lines.every((line) => line.state !== "problems")) {
    start = startProblem(
      app,
      "Didn't start",
      { kind: "not_started", errorType: null, message: app.error_message ?? null },
      null,
    );
  }
  const own = lineFor({
    app,
    activity,
    status,
    instance: null,
    start,
    trouble: {
      errors,
      failures: trouble.errors.length > 0 ? failuresOf(errors) : trouble.failures,
      refused: trouble.refused.filter((entry) => !names.has(entry.call.instance_name)),
    },
  });
  let label = running === lines.length ? `${running} running` : `${running} of ${lines.length} running`;
  if (own.state === "stopped") label = own.label;
  const state = own.problem
    ? "problems"
    : (APP_STATES.find((candidate) => lines.some((line) => line.state === candidate)) ?? own.state);
  return {
    ...own,
    state,
    // An instance that needs a restart makes the app a problem, whether or not it's left out.
    leftOut: own.leftOut && state === "stopped",
    label,
    run: null,
    runUnknown: false,
    href: own.problem?.href ?? appDetailPath(app.app_key),
  };
}

/** The lines that say something of their own: an app's instances when it has several, and its own problem. */
function speakingLines({ line, instances }: AppItem): AppLine[] {
  if (instances.length === 0) return [line];
  return line.problem ? [line, ...instances] : instances;
}

/** Whether an app has the status, on its own line or any instance's. */
export function hasState(item: AppItem, state: AppState): boolean {
  return speakingLines(item).some((line) => line.state === state);
}

/** The worst problem's color for a line's dot. An app with several instances takes the worst of theirs. */
export function problemTone({ line, instances }: AppItem): "bad" | "warn" | null {
  const tones = [line, ...instances].flatMap((entry) => entry.problem?.tone ?? []);
  if (tones.length === 0) return null;
  return tones.includes("bad") ? "bad" : "warn";
}

export function compareApps(sort: AppsSort): (a: AppItem, b: AppItem) => number {
  const rank = (item: AppItem) => (sort === "status" ? APP_STATES.indexOf(item.line.state) : 0);
  return (a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name);
}

/** An app with problems, as the headline lists it. */
export interface NamedProblem {
  appKey: string;
  name: string;
  href: string;
  /** "crashed: Didn't start". */
  what: string;
}

export interface HeadlineText {
  tone: HeadlineTone;
  title: string;
  problems: NamedProblem[];
  detail: string;
}

function namedProblem(item: AppItem): NamedProblem {
  const lines = speakingLines(item).filter((line) => line.problem);
  const what = lines
    .map(({ instance, problem }) => {
      const flags = problem?.flags.map((flag) => flag.text).join(", ") ?? "";
      return instance ? `${instance}: ${flags}` : flags;
    })
    .join("; ");
  const href = lines.length === 1 ? lines[0].href : appDetailPath(item.appKey);
  return { appKey: item.appKey, name: item.name, href, what };
}

/**
 * @param losses What was lost in the time range, `null` when that couldn't be read and `undefined` until it's known.
 */
export function headlineFor(items: readonly AppItem[], losses?: TimelineResponse["losses"]): HeadlineText {
  if (items.length === 0) {
    return {
      tone: "good",
      title: "No apps are set up.",
      problems: [],
      detail: "Apps you add to the config show up here.",
    };
  }
  const inState = (state: AppState) => items.filter((item) => item.line.state === state);
  const problems = inState("problems").sort(compareApps("name"));
  const running = inState("running").length;
  const leftOut = items.filter((item) => item.line.leftOut).length;
  const stopped = inState("stopped").length - leftOut;
  const unchecked = losses === null || items.some((item) => item.unchecked);
  const lost = !unchecked && losses !== undefined && losses.length > 0;

  const counts = [
    running > 0 && `${running} ${problems.length > 0 ? "more " : ""}running`,
    stopped > 0 && `${stopped} stopped`,
    leftOut > 0 && `${leftOut} left out by only_apps`,
  ].filter(Boolean);
  const detail = [
    counts.length > 0 && `${counts.join(", ")}.`,
    unchecked && "Some activity couldn't be read, so a failure or refused call may be missing.",
    lost && "Some history was lost, so a failure or refused call may be missing.",
  ]
    .filter(Boolean)
    .join(" ");

  if (problems.length > 0) {
    return {
      tone: problems.some((item) => problemTone(item) === "bad") ? "bad" : "warn",
      title: `${pluralize(problems.length, "app")} ${problems.length === 1 ? "has" : "have"} problems.`,
      problems: problems.map(namedProblem),
      detail,
    };
  }
  if (unchecked) return { tone: "warn", title: "Couldn't check every app.", problems: [], detail };
  if (lost) return { tone: "warn", title: "No problems found.", problems: [], detail };
  return { tone: "good", title: "No apps have problems.", problems: [], detail };
}
