/** Steps through the runs an Activity row stands for, opening one at a time. */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect } from "react";

import { getFailureRepeat } from "@/api/endpoints";
import { PILL_CLASS } from "@/components/new-look/new-look-page";
import { ErrorAlert } from "@/components/shared/error-alert";
import { Button } from "@/components/ui/button";
import { useTimeScope } from "@/hooks/use-time-scope";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { whenWords } from "@/utils/day-time";
import { isFailedRun } from "@/utils/run-description";

import { type Position, type RunEntry, runKey, type ShownRun } from "./app-detail-activity-model";
import { OPENED_INDENT } from "./app-detail-run";

const STEP_CLASS = cn(
  PILL_CLASS,
  "min-h-9 max-mobile:min-h-11 max-mobile:px-2.5 aria-disabled:cursor-default aria-disabled:opacity-50",
);

interface StepperProps {
  position: Position;
  /** The number the buttons step from: the run asked for, while `position` is still the one before it. */
  stepFrom?: number | null;
  nowMs: number;
  /** `null` goes to the latest, and stays on it as more runs arrive. */
  onStep: (nth: number | null) => void;
}

function Stepper({ position: { entry, nth, count }, stepFrom = nth, nowMs, onStep }: StepperProps) {
  const noun = isFailedRun(entry.run) ? "Failure" : "Run";
  // A button that can't be used stays focusable, so stepping to either end from the keyboard doesn't lose the place.
  const step = (label: string, to: number | null, enabled: boolean) => (
    <Button
      variant="outline"
      size="sm"
      className={STEP_CLASS}
      aria-disabled={!enabled}
      onClick={() => enabled && onStep(to)}
    >
      {label}
    </Button>
  );
  return (
    <div
      className={cn(
        OPENED_INDENT,
        "me-2 mt-0.5 mb-3 flex flex-wrap items-center justify-between gap-x-5 gap-y-2 border-y border-[var(--look-line)] py-2",
      )}
    >
      <span aria-live="polite" data-testid="repeat-position">
        <b className="font-semibold">{nth === null ? `${noun}, one of ${count}` : `${noun} ${nth} of ${count}`}</b>{" "}
        {whenWords(entry.ts, nowMs)}
      </span>
      <span className="flex gap-1.5">
        {step("First", 1, stepFrom !== 1)}
        {step("Previous", (stepFrom ?? 0) - 1, stepFrom !== null && stepFrom > 1)}
        {step("Next", (stepFrom ?? 0) + 1, stepFrom !== null && stepFrom < count)}
        {step("Latest", null, stepFrom === null || stepFrom < count)}
      </span>
    </div>
  );
}

interface RepeatsProps {
  /** The run to show, or `null` for the latest. */
  shown: ShownRun | null;
  onShow: (shown: ShownRun | null) => void;
  nowMs: number;
  /** What opens for one run. */
  children: (entry: RunEntry) => ReactNode;
}

/** A run and its quick repeats, all of them already loaded. */
export function QuickRepeats({ runs, shown, onShow, nowMs, children }: RepeatsProps & { runs: readonly RunEntry[] }) {
  // Found by its key, since older runs that load change every number. One that's gone falls back to the latest.
  const found = runs.findIndex(({ run }) => runKey(run) === shown?.from);
  const at = found === -1 ? 0 : found;
  const position = { entry: runs[at], nth: runs.length - at, count: runs.length };
  function step(nth: number | null) {
    if (nth === null) return onShow(null);
    const entry = runs[runs.length - nth];
    onShow({ from: runKey(entry.run), nth: null, since: null, entry });
  }
  return (
    <>
      {runs.length > 1 && <Stepper position={position} nowMs={nowMs} onStep={step} />}
      {children(position.entry)}
    </>
  );
}

/** A failure the server lists once however often it happened. Another one is loaded only when it's asked for. */
export function FailureRepeats({ latest, shown, onShow, nowMs, children }: RepeatsProps & { latest: RunEntry }) {
  const scope = useTimeScope();
  const executionId = latest.run.execution.execution_id;
  const total = latest.repeats?.count ?? 1;
  // An older failure's number is counted from a fixed run and a fixed start of the range, so it keeps meaning the same
  // run while newer failures arrive and a sliding range drops old ones.
  const nth = shown && (shown.nth ?? (shown.from === executionId ? total : null));
  // Nothing to ask: it's the latest one, and the count hasn't moved.
  const alreadyKnown = shown?.entry !== undefined && shown.from === executionId && nth === total;
  const query = useQuery({
    // The latest run and `total` are there to ask again, for the new count, when the failure repeats. In a sliding
    // range, `total` stays the same when an old failure drops out as a new one arrives. With overlapping runs, the
    // latest stays the same when an earlier one fails after it.
    queryKey: queryKeys.failureRepeat({
      from: shown?.from ?? "",
      nth,
      since: shown?.since ?? null,
      refetchOn: { latestId: executionId ?? null, total },
    }),
    queryFn: ({ signal }) => getFailureRepeat(shown?.from ?? "", nth ?? 1, shown?.since ?? null, signal),
    enabled: nth !== null && !alreadyKnown,
    placeholderData: keepPreviousData,
  });
  const answer = query.isPlaceholderData ? undefined : query.data;
  // An opened run's number is only known while it's the latest, so it's kept for when it no longer is.
  useEffect(() => {
    if (shown?.nth === null && nth !== null) onShow({ ...shown, nth });
  });

  let position: Position = { entry: latest, nth: total, count: total };
  if (shown?.entry) {
    // The newest copy, since one of its calls can have been waiting for an answer when the row opened.
    const entry = [latest, answer?.entry].find((copy) => copy?.run.execution.execution_id === shown.from);
    // While the count is asked for again, the last one stands.
    const counted = answer ?? (alreadyKnown || query.data?.nth !== nth ? undefined : query.data);
    position = { entry: entry ?? shown.entry, nth, count: Math.max(nth ?? 1, counted?.count ?? total) };
  } else if (shown) {
    // While it's asked for again, the last answer for this same step stands, but not one for another step.
    position = answer ?? (query.data?.nth === nth ? query.data : shown.before) ?? position;
  }

  function step(to: number | null) {
    if (to === null || !executionId) onShow(null);
    else onShow({ from: shown?.from ?? executionId, since: shown?.since ?? scope.since(), nth: to, before: position });
  }
  return (
    <>
      <Stepper
        position={position}
        // The server gives the newest when there aren't that many any more, so once it answers its number counts.
        stepFrom={shown && !shown.entry && !answer ? nth : position.nth}
        nowMs={nowMs}
        onStep={step}
      />
      {/* A run that's already here stays readable when only its new count can't be loaded. */}
      {shown && !shown.entry && query.isError ? (
        <div className={cn(OPENED_INDENT, "me-2 mb-3")}>
          <ErrorAlert>Couldn't read that run: {query.error.message}</ErrorAlert>
        </div>
      ) : (
        children(position.entry)
      )}
    </>
  );
}
