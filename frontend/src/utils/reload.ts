import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { reloadAllApps, reloadChangedApps, type ReloadResponse } from "@/api/endpoints";
import { pluralize } from "@/utils/format";

type AppReloadResult = ReloadResponse["apps"][number];

const SERVER_ERROR = 500;

const PAST_TENSE: Record<AppReloadResult["action"], string> = { reload: "reloaded", start: "started", stop: "stopped" };

/** How many waiting settings a message names before it only counts them. */
const NAMED_SETTINGS = 3;

/** Which settings the reload read a new value for that only a restart of Hassette puts in use. */
function waitingText({ settings_needing_restart: waiting = [] }: ReloadResponse): string | null {
  if (waiting.length === 0) return null;
  const what = waiting.length > NAMED_SETTINGS ? pluralize(waiting.length, "setting") : waiting.join(", ");
  return `${what} ${waiting.length === 1 ? "needs" : "need"} a Hassette restart`;
}

/**
 * What the reload did to how many apps, e.g. "5 apps reloaded, 1 app failed". If it did nothing, the settings that
 * wait for a restart, since they explain why, else `nothing`.
 */
export function reloadSummary(response: ReloadResponse, nothing: string): string {
  const { apps } = response;
  const counts = new Map<string, number>();
  for (const { action, result } of apps) {
    const outcome = result === "succeeded" ? PAST_TENSE[action] : result;
    counts.set(outcome, (counts.get(outcome) ?? 0) + 1);
  }
  const parts = [...counts].map(([outcome, count]) => `${pluralize(count, "app")} ${outcome}`);
  return parts.length > 0 ? parts.join(", ") : (waitingText(response) ?? nothing);
}

function describeProblem({ app_key, result, outcomes }: AppReloadResult): string {
  const reasons = outcomes.flatMap((o) => (o.result !== "succeeded" && o.reason ? [o.reason] : []));
  return `${app_key} ${result}${reasons.length > 0 ? `: ${[...new Set(reasons)].join("; ")}` : ""}`;
}

function errorMessage(name: string, err: unknown): string {
  const message = err instanceof Error ? err.message : String(err);
  // The server turned the request down: an invalid config, an expired session.
  if (err instanceof ApiError && err.status < SERVER_ERROR) {
    return `No apps were reloaded. ${message}`;
  }
  // A dropped connection or a proxy's 502 or 504 doesn't stop the reload.
  return `${name} may still be running: ${message}`;
}

/** Reload every app and show how it ended in a toast. Never rejects. */
export function reloadAllWithToast(): Promise<void> {
  return reloadWithToast("Reload all", reloadAllApps, "No apps to reload");
}

/** Reload the apps an edit affects and show how it ended in a toast. Never rejects. */
export function reloadChangedWithToast(): Promise<void> {
  return reloadWithToast("Reload changed", reloadChangedApps, "No app needed to restart");
}

async function reloadWithToast(name: string, reload: () => Promise<ReloadResponse>, nothing: string): Promise<void> {
  let response: ReloadResponse;
  try {
    response = await reload();
  } catch (err) {
    toast.error(errorMessage(name, err));
    return;
  }
  const problems = response.apps.filter(({ result }) => result !== "succeeded").map(describeProblem);
  const waiting = response.apps.length > 0 ? waitingText(response) : null; // else the summary says it
  const description = [...problems, ...(waiting ? [waiting] : [])].join("\n");
  const show = problems.length > 0 ? toast.error : toast.success;
  if (description) {
    show(reloadSummary(response, nothing), { description });
  } else {
    show(reloadSummary(response, nothing));
  }
}
