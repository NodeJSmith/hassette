import { useState } from "react";
import { toast } from "sonner";

import { MAIN_PILL_CLASS, PILL_CLASS } from "@/components/new-look/new-look-page";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { nameList } from "@/utils/format";

import { ApiError } from "../../api/client";
import type { ActionResponse } from "../../api/endpoints";
import { reloadApp, reloadInstance, startApp, startInstance, stopApp, stopInstance } from "../../api/endpoints";
import { useAsyncAction } from "../../hooks/use-async-action";
import { type ActionName, type PlannedAction } from "../../utils/instances";

interface ActionConfig {
  request: (appKey: string) => Promise<ActionResponse>;
  instanceRequest: (appKey: string, instanceName: string) => Promise<ActionResponse>;
  /** The button's label while the action runs. */
  running: string;
  verb: string;
  outcome: string;
}

// `verb` reads as "Failed to <verb>", `outcome` as "App '<key>' <outcome>". The `satisfies`
// clause makes a missing/mis-shaped entry for any of the three actions a compile error rather
// than a runtime surprise the first time that action's button is clicked.
const ACTIONS = {
  start: { request: startApp, instanceRequest: startInstance, running: "Starting…", verb: "start", outcome: "started" },
  stop: { request: stopApp, instanceRequest: stopInstance, running: "Stopping…", verb: "stop", outcome: "stopped" },
  reload: {
    request: reloadApp,
    instanceRequest: reloadInstance,
    running: "Reloading…",
    verb: "reload",
    outcome: "reloaded",
  },
} satisfies Record<ActionName, ActionConfig>;

/** A failure's toast stays long enough to read a line per instance. */
const FAILURE_TOAST_MS = 15_000;

type Outcome = ActionResponse["outcomes"][number];

/** The instances the action changed: not already where it would put them, nor left stopped by a reload. */
function actedOn(outcomes: readonly Outcome[]): Outcome[] {
  return outcomes.filter((entry) => !entry.left_stopped && !entry.unchanged);
}

/** "kitchen left stopped" for the instances a reload didn't start, else nothing. */
function leftStoppedLine(outcomes: readonly Outcome[]): string[] {
  const left = outcomes.filter((entry) => entry.left_stopped).map((entry) => entry.instance_name);
  return left.length > 0 ? [`${nameList(left)} left stopped`] : [];
}

function capitalized(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** An action that reached several instances and didn't succeed on all of them: a line each, then the ones it did. */
function reportPartialFailure(appKey: string, name: ActionName, error: ApiError): boolean {
  const { verb, outcome } = ACTIONS[name];
  const outcomes = error.outcomes ?? [];
  const failed = outcomes.filter((entry) => entry.result !== "succeeded");
  // A removed or blocked app's refusal also lists what it stopped on the way, all succeeded: its message says why.
  if (outcomes.length < 2 || failed.length === 0) return false;
  const done = actedOn(outcomes).filter((entry) => entry.result === "succeeded");
  const lines = failed.map((entry) => {
    const reason = entry.reason ?? (entry.result === "refused" ? "needs a Hassette restart" : "failed");
    const restart = entry.result === "failed" && entry.needs_restart ? "; it needs a Hassette restart" : "";
    return `${entry.instance_name}: ${reason}${restart}`;
  });
  if (done.length > 0) lines.push(`${capitalized(outcome)}: ${nameList(done.map((entry) => entry.instance_name))}.`);
  lines.push(...leftStoppedLine(outcomes).map((line) => `${line}.`));
  toast.error(`Failed to ${verb} ${failed.length} of ${outcomes.length} instances of '${appKey}'`, {
    description: lines.join("\n"),
    classNames: { description: "whitespace-pre-line" },
    duration: FAILURE_TOAST_MS,
  });
  return true;
}

// The request returns 200 once the action has finished on every instance, and an error
// (409/500) naming each instance it didn't succeed on otherwise; the toast shows either.
// The status changes themselves arrive over the WebSocket.
async function performAction(appKey: string, name: ActionName, instance?: string) {
  const { request, instanceRequest, verb, outcome } = ACTIONS[name];
  let response: ActionResponse;
  try {
    if (instance) {
      response = await instanceRequest(appKey, instance);
      if (response.instance_name !== instance) {
        console.warn(
          `Requested instance '${instance}' of '${appKey}' but server confirmed instance '${response.instance_name}'`,
        );
      }
    } else {
      response = await request(appKey);
    }
  } catch (err) {
    if (!instance && err instanceof ApiError && reportPartialFailure(appKey, name, err)) throw err;
    const message = err instanceof Error ? err.message : String(err);
    if (instance) {
      toast.error(`Failed to ${verb} instance '${instance}' of '${appKey}': ${message}`);
    } else {
      toast.error(`Failed to ${verb} '${appKey}': ${message}`);
    }
    throw err;
  }
  const done = actedOn(response.outcomes);
  const several = response.outcomes.length > 1;
  let subject = instance ? `Instance '${instance}' of '${appKey}'` : `App '${appKey}'`;
  if (!instance && several && done.length > 0) {
    subject = `${nameList(done.map((entry) => entry.instance_name))} of '${appKey}'`;
  }
  const nothingStarted = done.length === 0 && response.outcomes.some((entry) => entry.left_stopped);
  // A success can carry a note, such as newer code on disk that this action didn't load. With several instances,
  // the ones left stopped are named instead of repeating their reason.
  const reasons = (several ? done : response.outcomes).flatMap((o) => (o.reason ? [o.reason] : []));
  const notes = [...new Set([...(several ? leftStoppedLine(response.outcomes) : []), ...reasons])];
  const show = nothingStarted ? toast.info : toast.success;
  const title = `${subject} ${nothingStarted ? "left stopped" : outcome}`;
  if (notes.length > 0) {
    show(title, { description: notes.join("; ") });
  } else {
    show(title);
  }
}

interface Props {
  appKey: string;
  actions: readonly PlannedAction[];
}

/** The header's Start, Reload and Stop pills. At most one is filled: Start when it's offered, else Reload. */
export function ActionButtons({ appKey, actions }: Props) {
  const { loading, run } = useAsyncAction();
  const [asking, setAsking] = useState<PlannedAction | null>(null);

  // The app's status moves while an action runs, which changes what's offered. The buttons that were on screen stay
  // until it ends, so the pressed one doesn't vanish.
  const [pressed, setPressed] = useState<{ action: ActionName; actions: readonly PlannedAction[] } | null>(null);
  const running = loading ? pressed : null;
  const shown = running?.actions ?? actions;

  const exec = ({ action, instance }: PlannedAction) => {
    setPressed({ action, actions });
    void run(() => performAction(appKey, action, instance));
  };

  const main = shown.some(({ action }) => action === "start") ? "start" : "reload";

  return (
    <>
      <div className="flex flex-wrap gap-2" data-role="action-buttons" data-testid="action-buttons">
        {shown.map((planned) => {
          const { action, instance } = planned;
          const isRunning = running?.action === action;
          return (
            <Button
              key={action}
              variant="outline"
              size="sm"
              className={action === main ? MAIN_PILL_CLASS : PILL_CLASS}
              data-testid={instance ? `btn-${action}-${appKey}-${instance}` : `btn-${action}-${appKey}`}
              disabled={loading}
              onClick={() => (planned.confirm ? setAsking(planned) : exec(planned))}
              // Left out while it runs, so a screen reader says "Starting…" too.
              aria-label={isRunning ? undefined : planned.ariaLabel}
            >
              {isRunning ? ACTIONS[action].running : planned.label}
            </Button>
          );
        })}
      </div>
      <AlertDialog open={asking !== null} onOpenChange={(open) => !open && setAsking(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{asking?.confirm?.title}</AlertDialogTitle>
            <AlertDialogDescription>{asking?.confirm?.body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant={asking?.action === "stop" ? "destructive" : "default"}
              data-testid="confirm-btn-danger"
              onClick={() => {
                if (asking) exec(asking);
                setAsking(null);
              }}
            >
              {asking?.label}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
