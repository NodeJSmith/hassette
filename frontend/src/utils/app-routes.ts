import type { CallTargetKind } from "@/api/endpoints";

/** What ran: a bus listener's handler, or a scheduled job. */
export type ExecutionKind = "handler" | "job";

export type AppDetailTab = "activity" | "code" | "logs" | "config";

type QueryValue = string | number | null | undefined;

type RouteQuery = Partial<Record<"instance" | "line", QueryValue>>;

function buildQuery(query?: Record<string, QueryValue>): string {
  if (!query) return "";

  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== null && value !== undefined && value !== "") params.set(key, String(value));
  }

  const queryString = params.toString();
  return queryString ? `?${queryString}` : "";
}

export const DIAGNOSTICS_PATH = "/diagnostics";
export const LOGS_PATH = "/logs";
export const ACCOUNT_PATH = "/account";

export interface NavPage {
  path: string;
  label: string;
  testId: string;
}

export const NAV_PAGES: readonly NavPage[] = [
  { path: "/apps", label: "Apps", testId: "nav-apps" },
  { path: LOGS_PATH, label: "Logs", testId: "nav-logs" },
  { path: "/config", label: "Config", testId: "nav-config" },
  { path: "/diagnostics", label: "Diagnostics", testId: "nav-diagnostics" },
  { path: ACCOUNT_PATH, label: "Account", testId: "nav-account" },
];

export const HOME_PATH = "/apps";

/** A target of apps' calls: what kind of thing it is, and its id in Home Assistant. */
export interface TargetRef {
  kind: CallTargetKind;
  id: string;
}

// A `Record` so that a kind added on the server doesn't compile until it's listed.
const TARGET_KINDS: Record<CallTargetKind, true> = { entity: true, device: true, area: true, floor: true, label: true };

/** Apps, showing only the calls to one target. */
export function targetCallsPath({ kind, id }: { kind: string; id: string }): string {
  return HOME_PATH + buildQuery({ target: `${kind}:${id}` });
}

/** The target a `?target=entity:light.kitchen` names, or null when it names none. */
export function parseTargetParam(param: string | null): TargetRef | null {
  const [, prefix, id] = param?.match(/^(\w+):(.+)$/) ?? [];
  const kind = (Object.keys(TARGET_KINDS) as CallTargetKind[]).find((candidate) => candidate === prefix);
  return kind ? { kind, id } : null;
}

/** Apps as it was last shown. Its time range is left out: the top bar already has the one picked since. */
export function appsReturnPath(query: string): string {
  const params = new URLSearchParams(query);
  params.delete("window");
  return HOME_PATH + buildQuery(Object.fromEntries(params));
}

/** The removed Handlers page's address, which old links still point at. */
export const HANDLERS_PATH = "/handlers";
export const CONFIG_PATH = "/config";
export const LOGIN_PATH = "/login";
export const SETUP_PATH = "/setup";

/** Whether anything on a page depends on the time range: Config, Account, and an app's Config and Code tabs don't. */
export function usesTimeRange(pathname: string): boolean {
  const [root, , tab] = pathname.split("/").filter(Boolean);
  if (root === "config" || root === "account") return false;
  return !(root === "apps" && (tab === "config" || tab === "code"));
}

/**
 * Parse an `?instance=` query value into an instance name.
 *
 * Returns undefined for absent or empty values, which callers treat as "the user did not pick an
 * instance". Whether the name matches a configured instance is checked against the manifest, not here.
 */
export function parseInstanceParam(param: string | null): string | undefined {
  if (param === null) return undefined;
  const trimmed = param.trim();
  return trimmed === "" ? undefined : trimmed;
}

export function appDetailPath(appKey: string, tab?: AppDetailTab, query?: RouteQuery): string {
  // Activity is the app's own page, so it has no segment.
  const path = tab && tab !== "activity" ? `/apps/${appKey}/${tab}` : `/apps/${appKey}`;
  return path + buildQuery(query);
}

/** The URL segment naming a handler or job: the database entity name, not the "handler"/"job" that `kind` fields in
 *  the API carry. `urlKindFor` converts. */
export type HandlerKind = "listener" | "job";

export function urlKindFor(executionKind: ExecutionKind): HandlerKind {
  return executionKind === "handler" ? "listener" : "job";
}

export function handlerPath(appKey: string, kind: HandlerKind, handlerId: number | string, query?: RouteQuery): string {
  return `/apps/${appKey}/handlers/${kind}/${handlerId}` + buildQuery(query);
}

export function executionPath(
  appKey: string,
  kind: HandlerKind,
  handlerId: number | string,
  executionId: string,
  query?: RouteQuery,
): string {
  return `/apps/${appKey}/handlers/${kind}/${handlerId}/exec/${executionId}` + buildQuery(query);
}

/**
 * Where an old `/handlers` link goes. One filtered to an app opens that app, whose page lists its handlers and jobs;
 * any other opens Apps. A search carries over to the page it lands on, and so does the time range.
 */
export function handlersRedirectPath(search: string): string {
  const old = new URLSearchParams(search);
  const app = old.get("app");
  const path = app ? `/apps/${encodeURIComponent(app)}` : HOME_PATH;
  return path + buildQuery({ search: old.get("search"), window: old.get("window") });
}

/** What Logs shows around a moment: every app's lines a few minutes either side. */
export interface LogsAround {
  /** Epoch seconds. */
  at: number;
  /** A run whose own lines are marked. */
  executionId?: string | null;
  /** One line to mark, for a line written outside a run (`LogEntry.id`). */
  lineId?: number | null;
  /** The in-app path to go back to, which adds a "Back to the run" link. */
  from?: string | null;
}

/** The "Logs around this time" link. */
export function logsAroundPath({ at, executionId, lineId, from }: LogsAround): string {
  return "/logs" + buildQuery({ at, execution_id: executionId, line_id: lineId, from });
}

/** Whether a URL shows Logs around a moment, where no time range applies. */
export function isLogsAround(path: string, query: (key: string) => string | null): boolean {
  return path === "/logs" && (query("at") !== null || query("execution_id") !== null);
}

export function logEntryExecutionHref(entry: {
  app_key?: string | null;
  execution_kind?: string | null;
  listener_id?: number | null;
  job_id?: number | null;
  execution_id?: string | null;
  instance_name?: string | null;
}): string | null {
  if (!entry.app_key || !entry.execution_id || !entry.execution_kind) return null;
  if (entry.execution_kind === "handler" && entry.listener_id !== null && entry.listener_id !== undefined) {
    return executionPath(entry.app_key, "listener", entry.listener_id, entry.execution_id, {
      instance: entry.instance_name,
    });
  }
  if (entry.execution_kind === "job" && entry.job_id !== null && entry.job_id !== undefined) {
    return executionPath(entry.app_key, "job", entry.job_id, entry.execution_id, {
      instance: entry.instance_name,
    });
  }
  return null;
}
