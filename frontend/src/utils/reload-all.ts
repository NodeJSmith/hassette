import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { reloadAllApps, type ReloadAllResponse } from "@/api/endpoints";
import { pluralize } from "@/utils/format";

type AppReloadResult = ReloadAllResponse["apps"][number];

const SERVER_ERROR = 500;

const PAST_TENSE: Partial<Record<string, string>> = { reload: "reloaded", start: "started", stop: "stopped" };

/** What the reload did to how many apps, e.g. "5 apps reloaded, 1 app failed". */
export function reloadAllSummary({ apps }: ReloadAllResponse): string {
  const counts = new Map<string, number>();
  for (const { action, result } of apps) {
    const outcome = result === "succeeded" ? (PAST_TENSE[action] ?? action) : result;
    counts.set(outcome, (counts.get(outcome) ?? 0) + 1);
  }
  const parts = [...counts].map(([outcome, count]) => `${pluralize(count, "app")} ${outcome}`);
  return parts.length > 0 ? parts.join(", ") : "No apps to reload";
}

function describeProblem({ app_key, result, outcomes }: AppReloadResult): string {
  const reasons = outcomes.flatMap((o) => (o.result !== "succeeded" && o.reason ? [o.reason] : []));
  return `${app_key} ${result}${reasons.length > 0 ? `: ${[...new Set(reasons)].join("; ")}` : ""}`;
}

function errorMessage(err: unknown): string {
  const message = err instanceof Error ? err.message : String(err);
  // The server turned the request down: an invalid config, an expired session.
  if (err instanceof ApiError && err.status < SERVER_ERROR) {
    return `No apps were reloaded. ${message}`;
  }
  // A dropped connection or a proxy's 502 or 504 doesn't stop the reload.
  return `Reload all may still be running: ${message}`;
}

/** Reload every app and show how it ended in a toast. Never rejects. */
export async function reloadAllWithToast(): Promise<void> {
  let response: ReloadAllResponse;
  try {
    response = await reloadAllApps();
  } catch (err) {
    toast.error(errorMessage(err));
    return;
  }
  const problems = response.apps.filter(({ result }) => result !== "succeeded");
  if (problems.length > 0) {
    toast.error(reloadAllSummary(response), { description: problems.map(describeProblem).join("\n") });
  } else {
    toast.success(reloadAllSummary(response));
  }
}
