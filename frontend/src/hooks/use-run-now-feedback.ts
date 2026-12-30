import { useEffect, useRef } from "react";
import { toast } from "sonner";

import { useJobExecution } from "./use-scoped-execution";

/** Max time to wait for an execution record after Run Now submission before showing the timeout fallback. */
export const RUN_NOW_FEEDBACK_TIMEOUT_MS = 8000;

interface RunNowFeedback {
  /** Arm the watcher before submitting, so a completion event racing the POST isn't missed. */
  startWatching: () => void;
  /** Disarm the watcher without a toast — call when the submission itself fails. */
  cancelWatching: () => void;
}

/** Suppressed/dropped invocations never emit an execution event, so a timeout fallback toast is the only signal for them. */
export function useRunNowFeedback(jobId: number): RunNowFeedback {
  const execution = useJobExecution(jobId);
  const isWatchingRef = useRef(false);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!isWatchingRef.current) return;
    if (execution === undefined) return;
    isWatchingRef.current = false;
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    toast.success("Execution recorded");
  }, [execution]);

  useEffect(
    () => () => {
      if (timeoutRef.current) clearTimeout(timeoutRef.current);
    },
    [],
  );

  const startWatching = () => {
    isWatchingRef.current = true;
    if (timeoutRef.current) clearTimeout(timeoutRef.current);
    timeoutRef.current = setTimeout(() => {
      if (!isWatchingRef.current) return;
      isWatchingRef.current = false;
      toast.error("No execution recorded");
    }, RUN_NOW_FEEDBACK_TIMEOUT_MS);
  };

  const cancelWatching = () => {
    isWatchingRef.current = false;
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current);
      timeoutRef.current = null;
    }
  };

  return { startWatching, cancelWatching };
}
