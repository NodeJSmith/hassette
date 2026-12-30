import type { ReactNode } from "react";

import { Row } from "@/components/new-look/row";
import { Called, Flag, HandlerName, refusalReason, RunText, unnamedCaller } from "@/components/new-look/run-text";
import { TriggerIcon } from "@/components/new-look/trigger-icon";
import { clockTime, dayAndTime, dayName } from "@/utils/day-time";
import { nameList, pluralize, sentenceEnd } from "@/utils/format";
import {
  calledParts,
  type EntityName,
  isFailedRun,
  isRefused,
  runIcon,
  sentenceText,
  triggerSentence,
} from "@/utils/run-description";

import {
  type AppItem,
  type AppsView,
  type Problem,
  type ProblemDetail,
  runHref,
  runUnknown,
  shownRun,
} from "./apps-model";

interface AppRowProps {
  item: AppItem;
  view: AppsView;
  name: EntityName;
  nowMs: number;
  /** Set when the row sits under a heading or in the panel of problems, where a time today needs no "Today". Clear
   *  in the A to Z list. */
  grouped: boolean;
}

const BLOCK_REASONS: Record<string, ReactNode> = {
  only_app: (
    <>
      Left out by <code>hassette run --app</code>.
    </>
  ),
};

function problemLine(detail: ProblemDetail, name: EntityName): ReactNode {
  switch (detail.kind) {
    case "needs_restart":
      return <>Restart Hassette to recover it. {detail.reason && sentenceEnd(detail.reason)}</>;
    case "blocked":
      return detail.reason ? (BLOCK_REASONS[detail.reason] ?? sentenceEnd(detail.reason)) : "It was blocked.";
    case "not_started":
      if (!detail.errorType && !detail.message) return "It failed to start.";
      return (
        <>
          Failed to start: {detail.errorType && <code>{detail.errorType}</code>}
          {detail.errorType && detail.message && ": "}
          {detail.message ? sentenceEnd(detail.message) : "."}
        </>
      );
    case "failed_run":
      return (
        <>
          {detail.handler ? <HandlerName method={detail.handler.handler_method} /> : "A run"} raised{" "}
          {detail.errorType ? <code>{detail.errorType}</code> : "an error"}
          {detail.message ? `: ${sentenceEnd(detail.message)}` : "."}
        </>
      );
    case "refused":
      return (
        <>
          {detail.handler ? <HandlerName method={detail.handler.handler_method} /> : unnamedCaller(detail.call)}{" "}
          <Called calls={[detail.call]} name={name} />. {sentenceEnd(refusalReason(detail.call))}
        </>
      );
  }
}

function problemSearchText(detail: ProblemDetail, name: EntityName): string {
  switch (detail.kind) {
    case "needs_restart":
      return detail.reason;
    case "blocked":
      return detail.reason ?? "";
    case "not_started":
      return `${detail.errorType ?? ""} ${detail.message ?? ""}`;
    case "failed_run":
      return `${detail.handler?.handler_method ?? ""} ${detail.errorType ?? ""} ${detail.message}`;
    case "refused": {
      const called = sentenceText(calledParts([detail.call], 1, name));
      return `${detail.handler?.handler_method ?? ""} ${called} ${refusalReason(detail.call)}`;
    }
  }
}

/** Everything a search matches against: the app's names, what went wrong and what its row says it did. */
export function searchText(item: AppItem, view: AppsView, name: EntityName): string {
  const run = shownRun(item, view);
  const parts = [item.name, item.appKey, item.className, item.stopped?.line ?? ""];
  if (item.problem) {
    parts.push(problemSearchText(item.problem.detail, name), ...item.problem.flags.map((flag) => flag.text));
  }
  if (run) {
    parts.push(
      run.handler.handler_method,
      sentenceText(triggerSentence(run, name)),
      sentenceText(calledParts(run.calls, run.call_count, name)),
      run.execution.error_type ?? "",
    );
  }
  return parts.join(" ").toLowerCase();
}

/** "kitchen stopped", or "kitchen stopped after 3 runs failed", on the row of an app whose other instances run. */
function IdleInstances({ item }: { item: AppItem }) {
  if (item.idle.length === 0) return null;
  const after = item.earlier.length > 0 ? ` after ${nameList(item.earlier)}` : "";
  return (
    <span>
      {nameList(item.idle)} stopped{after}
    </span>
  );
}

function ProblemRow({
  item,
  problem,
  name,
  nowMs,
  grouped,
}: Pick<AppRowProps, "item" | "name" | "nowMs" | "grouped"> & { problem: Problem }) {
  const { detail, at } = problem;
  const instance = "instance" in detail ? detail.instance : null;
  let time: string | null = null;
  if (at !== null) time = grouped && dayName(at, nowMs) === "Today" ? clockTime(at) : dayAndTime(at, nowMs);
  return (
    <Row
      href={problem.href}
      testId={`app-row-${item.appKey}`}
      icon={<TriggerIcon kind={problem.tone} />}
      title={item.name}
      status={
        <>
          {problem.flags.map((flag) => (
            <Flag key={flag.text} tone={flag.tone}>
              {flag.text}
            </Flag>
          ))}
          {item.stopped && <span>{item.stopped.label}</span>}
          <IdleInstances item={item} />
          {time && <span>{time}</span>}
        </>
      }
    >
      {instance && <>{instance}: </>}
      {problemLine(detail, name)}
    </Row>
  );
}

export function AppRow({ item, view, name, nowMs, grouped }: AppRowProps) {
  if (item.problem) {
    return <ProblemRow item={item} problem={item.problem} name={name} nowMs={nowMs} grouped={grouped} />;
  }
  const testId = `app-row-${item.appKey}`;
  if (item.stopped) {
    return (
      <Row
        href={runHref(item, null)}
        testId={testId}
        icon={<TriggerIcon kind="none" />}
        title={item.name}
        status={<span>{item.stopped.label}</span>}
      >
        {item.stopped.line}
        {item.earlier.length > 0 && ` Earlier, ${nameList(item.earlier)}.`}
      </Row>
    );
  }
  const run = shownRun(item, view);
  if (!run) {
    return (
      <Row
        href={runHref(item, null)}
        testId={testId}
        icon={<TriggerIcon kind="none" />}
        title={item.name}
        status={
          <>
            <IdleInstances item={item} />
            {!grouped && !runUnknown(item, view) && <span>No runs recorded</span>}
          </>
        }
      >
        {runUnknown(item, view) ? "Its runs couldn't be read." : "Waiting for a trigger."}
      </Row>
    );
  }

  const started = run.execution.execution_start_ts;
  const day = dayName(started, nowMs);
  // A day's heading already names it. The group of apps that only ran holds every day, so its rows say which.
  const onlyRan = view === "action" && !item.action && !item.actionUnknown;
  const namedByGroup = grouped && day !== "Earlier" && !onlyRan;
  const refused = run.calls.filter(isRefused).length;
  return (
    <Row
      href={runHref(item, run)}
      testId={testId}
      icon={<TriggerIcon kind={runIcon(run)} />}
      title={item.name}
      status={
        <>
          {isFailedRun(run) && (
            <Flag tone="bad">{run.execution.status === "timed_out" ? "Run timed out" : "Run failed"}</Flag>
          )}
          {refused > 0 && <Flag tone="warn">{pluralize(refused, "call")} refused</Flag>}
          <IdleInstances item={item} />
          <span>{namedByGroup ? clockTime(started) : dayAndTime(started, nowMs)}</span>
        </>
      }
    >
      <RunText run={run} name={name} />
    </Row>
  );
}
