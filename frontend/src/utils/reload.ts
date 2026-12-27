import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { reloadAllApps, reloadChangedApps, type ReloadResponse } from "@/api/endpoints";
import { pluralize } from "@/utils/format";

type AppReloadResult = ReloadResponse["apps"][number];

const SERVER_ERROR = 500;

const PAST_TENSE: Record<AppReloadResult["action"], string> = { reload: "reloaded", start: "started", stop: "stopped" };

/** What the reload did to how many apps, e.g. "5 apps reloaded, 1 app failed", or `nothing` if it did nothing. */
export function reloadSummary({ apps }: ReloadResponse, nothing: string): string {
  const counts = new Map<string, number>();
  for (const { action, result } of apps) {
    const outcome = result === "succeeded" ? PAST_TENSE[action] : result;
    counts.set(outcome, (counts.get(outcome) ?? 0) + 1);
  }
  const parts = [...counts].map(([outcome, count]) => `${pluralize(count, "app")} ${outcome}`);
  return parts.length > 0 ? parts.join(", ") : nothing;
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
  return reloadWithToast("Reload changed", reloadChangedApps, "No app is affected by a change");
}

async function reloadWithToast(name: string, reload: () => Promise<ReloadResponse>, nothing: string): Promise<void> {
  let response: ReloadResponse;
  try {
    response = await reload();
  } catch (err) {
    toast.error(errorMessage(name, err));
    return;
  }
  const problems = response.apps.filter(({ result }) => result !== "succeeded");
  if (problems.length > 0) {
    toast.error(reloadSummary(response, nothing), { description: problems.map(describeProblem).join("\n") });
  } else {
    toast.success(reloadSummary(response, nothing));
  }
}
