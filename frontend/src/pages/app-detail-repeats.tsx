/** Steps through the runs an Activity row stands for, opening one at a time. */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";

import { getFailureRepeat } from "@/api/endpoints";
import { PILL_CLASS } from "@/components/new-look/new-look-page";
import { ErrorAlert } from "@/components/shared/error-alert";
import { Button } from "@/components/ui/button";
import { useTimeScope } from "@/hooks/use-time-scope";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { whenWords } from "@/utils/day-time";
import { isFailedRun } from "@/utils/run-description";

import type { RunEntry } from "./app-detail-activity-model";
import { OPENED_INDENT } from "./app-detail-run";

const STEP_CLASS = cn(
  PILL_CLASS,
  "min-h-9 max-mobile:min-h-11 max-mobile:px-2.5 aria-disabled:cursor-default aria-disabled:opacity-50",
);

interface StepperProps {
  entry: RunEntry;
  /** Which run is open, counted from the oldest as 1. */
  nth: number;
  /** The run the buttons step from: the one asked for, while `entry` is still the one before it. */
  stepFrom?: number;
  count: number;
  nowMs: number;
  /** `null` goes to the latest, and stays on it as more runs arrive. */
  onStep: (nth: number | null) => void;
}

function Stepper({ entry, nth, stepFrom = nth, count, nowMs, onStep }: StepperProps) {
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
        <b className="font-semibold">
          {isFailedRun(entry.run) ? "Failure" : "Run"} {nth} of {count}
        </b>{" "}
        {whenWords(entry.ts, nowMs)}
      </span>
      <span className="flex gap-1.5">
        {step("First", 1, stepFrom > 1)}
        {step("Previous", stepFrom - 1, stepFrom > 1)}
        {step("Next", stepFrom + 1 < count ? stepFrom + 1 : null, stepFrom < count)}
        {step("Latest", null, stepFrom < count)}
      </span>
    </div>
  );
}

interface RepeatsProps {
  nowMs: number;
  /** What opens for one run. */
  children: (entry: RunEntry) => ReactNode;
}

/** Quick repeats of one run, all of them already loaded. */
export function QuickRepeats({ runs, nowMs, children }: RepeatsProps & { runs: readonly RunEntry[] }) {
  const [picked, setPicked] = useState<number | null>(null);
  const nth = Math.min(picked ?? runs.length, runs.length);
  const entry = runs[runs.length - nth];
  return (
    <>
      <Stepper entry={entry} nth={nth} count={runs.length} nowMs={nowMs} onStep={setPicked} />
      {children(entry)}
    </>
  );
}

/** A failure the server lists once however often it happened. Only the latest is loaded until another is asked for. */
export function FailureRepeats({ latest, nowMs, children }: RepeatsProps & { latest: RunEntry }) {
  const scope = useTimeScope();
  const executionId = latest.run.execution.execution_id;
  // The run to count from and the start of the range are kept from the first step on, so a number keeps meaning the
  // same run while newer failures arrive and a sliding range drops old ones.
  const [picked, setPicked] = useState<{ nth: number; from: string; since: number | null } | null>(null);
  const total = latest.repeats?.count ?? 1;
  const query = useQuery({
    // The latest run and `total` are there to ask again, for the new count, when the failure repeats. In a sliding
    // range, `total` stays the same when an old failure drops out as a new one arrives. With overlapping runs, the
    // latest stays the same when an earlier one fails after it.
    queryKey: queryKeys.failureRepeat({
      from: picked?.from ?? "",
      nth: picked?.nth ?? null,
      since: picked?.since ?? null,
      refetchOn: { latestId: executionId ?? null, total },
    }),
    queryFn: ({ signal }) => getFailureRepeat(picked?.from ?? "", picked?.nth ?? 1, picked?.since ?? null, signal),
    enabled: picked !== null,
    placeholderData: keepPreviousData,
  });

  const waiting = picked !== null && (query.data === undefined || query.isPlaceholderData);
  const shown = picked && query.data ? query.data : { entry: latest, nth: total, count: total };
  function step(nth: number | null) {
    if (nth === null || !executionId) setPicked(null);
    else setPicked({ from: picked?.from ?? executionId, since: picked ? picked.since : scope.since(), nth });
  }
  return (
    <>
      <Stepper
        entry={shown.entry}
        nth={shown.nth}
        // The server gives the newest when there aren't that many any more, so once it answers its number counts.
        stepFrom={waiting ? picked.nth : shown.nth}
        count={shown.count}
        nowMs={nowMs}
        onStep={step}
      />
      {picked && query.isError ? (
        <div className={cn(OPENED_INDENT, "me-2 mb-3")}>
          <ErrorAlert>Couldn't read that run: {query.error.message}</ErrorAlert>
        </div>
      ) : (
        children(shown.entry)
      )}
    </>
  );
}
