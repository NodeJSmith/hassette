import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "wouter";

import { Dot, type DotTone } from "@/components/new-look/dot";
import { Panel } from "@/components/new-look/panel";
import { ROW_COVER, useRowLink } from "@/components/new-look/row";
import { Called, Flag, HandlerName } from "@/components/new-look/run-text";
import { cn } from "@/lib/utils";
import { clockTime, dayAndTime, dayName, whenInSentence } from "@/utils/day-time";
import { nameList } from "@/utils/format";
import { calledParts, type EntityName, isFailedRun, sentenceText, triggerSentence } from "@/utils/run-description";

import { type AppItem, type AppLine, type AppState, type Problem, type ProblemDetail, problemTone } from "./apps-model";

const BLOCK_REASONS: Record<string, ReactNode> = {
  only_app: (
    <>
      Left out by <code>hassette run --app</code>
    </>
  ),
};

/** What the last action column says about a problem. The whole message is a click away, on the page the row opens. */
function problemText(detail: ProblemDetail, name: EntityName): ReactNode {
  switch (detail.kind) {
    case "needs_restart":
      return "Restart Hassette to recover it";
    case "blocked":
      return detail.reason && (BLOCK_REASONS[detail.reason] ?? detail.reason);
    case "not_started":
      return detail.errorType ? (
        <>
          <code>{detail.errorType}</code> while starting
        </>
      ) : (
        detail.message
      );
    case "failed_run":
      return (
        <>
          {detail.handler ? <HandlerName method={detail.handler.handler_method} /> : "A run"} raised{" "}
          {detail.errorType ? <code>{detail.errorType}</code> : "an error"}
        </>
      );
    case "refused":
      return <Called calls={[detail.call]} name={name} startsLine />;
  }
}

/** What a line's app or instance did last. */
function LastAction({ line, name, nowMs }: { line: AppLine; name: EntityName; nowMs: number }) {
  const { problem, run, runUnknown, state, earlier } = line;
  if (problem) return problemText(problem.detail, name);
  if (state === "stopped") return earlier.length > 0 ? `Earlier, ${nameList(earlier)}` : null;
  if (!run) return runUnknown ? "Couldn't read the runs" : "No runs";
  if (isFailedRun(run)) {
    const { status, error_type: errorType } = run.execution;
    return (
      <>
        <HandlerName method={run.handler.handler_method} />{" "}
        {status === "timed_out" ? "timed out" : <>raised {errorType ? <code>{errorType}</code> : "an error"}</>}
      </>
    );
  }
  if (run.call_count > 0) return <Called calls={run.calls} callCount={run.call_count} name={name} startsLine />;
  const started = run.execution.execution_start_ts;
  const at = dayName(started, nowMs) === "Today" ? clockTime(started) : whenInSentence(started, nowMs);
  // With the last action unread, the app can't be said to have made no calls.
  return runUnknown ? `Last ran ${at}` : `No calls, last ran ${at}`;
}

/** When the last action column's thing happened. A run with no calls says its time there instead. */
function actionTime({ problem, run, state }: AppLine): number | null {
  if (problem) return problem.at;
  if (state === "stopped" || !run) return null;
  return run.call_count > 0 || isFailedRun(run) ? run.execution.execution_start_ts : null;
}

function problemSearchText({ detail, flags }: Problem, name: EntityName): string {
  const said = flags.map((flag) => flag.text).join(" ");
  switch (detail.kind) {
    case "needs_restart":
    case "blocked":
      return `${said} ${detail.reason ?? ""}`;
    case "not_started":
      return `${said} ${detail.errorType ?? ""} ${detail.message ?? ""}`;
    case "failed_run":
      return `${said} ${detail.handler?.handler_method ?? ""} ${detail.errorType ?? ""} ${detail.message}`;
    case "refused":
      return `${said} ${detail.handler?.handler_method ?? ""} ${sentenceText(calledParts([detail.call], 1, name))}`;
  }
}

function lineSearchText({ instance, problem, run }: AppLine, name: EntityName): string {
  const parts = [instance ?? "", problem ? problemSearchText(problem, name) : ""];
  if (run) {
    parts.push(
      run.handler.handler_method,
      sentenceText(triggerSentence(run, name)),
      sentenceText(calledParts(run.calls, run.call_count, name)),
      run.execution.error_type ?? "",
    );
  }
  return parts.join(" ");
}

/** Everything a search matches against: the app's names, its instances, what went wrong and what they did last. */
export function searchText(item: AppItem, name: EntityName): string {
  const lines = [item.line, ...item.instances].map((line) => lineSearchText(line, name));
  return [item.name, item.appKey, item.className, ...lines].join(" ").toLowerCase();
}

const STATE_TONES: Record<AppState, DotTone> = { problems: "bad", running: "good", stopped: "idle" };

const CELL_CLASS = "px-2 py-[9px] align-baseline max-mobile:p-0";
/** Text sits above the row's link, so it can be selected. */
const TEXT_CLASS = "relative";

function LineRow({ item, line, name, nowMs }: { item: AppItem; line: AppLine; name: EntityName; nowMs: number }) {
  const { link, onRowClick } = useRowLink();
  const isInstance = line.instance !== null;
  const own = isInstance || item.instances.length === 0;
  const tone = own ? (line.problem?.tone ?? null) : problemTone(item);
  const flags = line.problem?.flags ?? [];
  const at = actionTime(line);
  const title = line.instance ?? item.name;
  return (
    <tr
      className={cn(
        ROW_COVER.row,
        "hover:bg-[var(--look-hover)]",
        "max-mobile:grid max-mobile:grid-cols-[minmax(0,1fr)_auto_18px] max-mobile:gap-x-2.5 max-mobile:gap-y-0.5 max-mobile:px-1.5 max-mobile:py-2",
        !isInstance && "border-t border-[var(--look-line)] first:border-t-0",
      )}
      data-testid={isInstance ? `app-row-${item.appKey}-${line.instance}` : `app-row-${item.appKey}`}
      onClick={onRowClick}
    >
      <td
        className={cn(
          CELL_CLASS,
          ROW_COVER.firstCell,
          "w-[26%] [overflow-wrap:anywhere] max-mobile:w-auto",
          isInstance && "ps-7 max-mobile:ps-5",
        )}
      >
        <Link
          ref={link}
          href={line.href}
          aria-label={isInstance ? `${item.name}, ${line.instance}` : item.name}
          className={ROW_COVER.cover}
        />
        <span data-row-text className={cn(TEXT_CLASS, !isInstance && "font-semibold")}>
          {title}
        </span>
      </td>
      <td className={cn(CELL_CLASS, "w-[19%] max-mobile:w-auto")}>
        <span className="flex items-baseline gap-2">
          <Dot tone={tone ?? STATE_TONES[line.state]} className="size-[9px]" />
          <span data-row-text className={cn(TEXT_CLASS, line.state === "stopped" && "text-[var(--look-ink-dim)]")}>
            {(flags.length === 0 || !own) && (tone ? <Flag tone={tone}>{line.label}</Flag> : line.label)}
            {flags.map((flag) => (
              <span key={flag.text} className="block">
                <Flag tone={flag.tone}>{flag.text}</Flag>
              </span>
            ))}
          </span>
        </span>
      </td>
      <td
        className={cn(
          CELL_CLASS,
          "text-[var(--look-ink-dim)] max-mobile:col-start-1 max-mobile:row-start-2",
          isInstance && "max-mobile:ps-5",
        )}
      >
        {(own || line.problem) && (
          <span data-row-text className={TEXT_CLASS}>
            <LastAction line={line} name={name} nowMs={nowMs} />
          </span>
        )}
      </td>
      <td
        className={cn(
          CELL_CLASS,
          "text-end whitespace-nowrap text-[var(--look-ink-dim)] max-mobile:col-span-2 max-mobile:col-start-2 max-mobile:row-start-2",
        )}
      >
        {at !== null && (
          <span data-row-text className={TEXT_CLASS}>
            {dayName(at, nowMs) === "Today" ? clockTime(at) : dayAndTime(at, nowMs)}
          </span>
        )}
      </td>
      <td className={cn(CELL_CLASS, "w-[26px] max-mobile:col-start-3 max-mobile:row-start-1 max-mobile:w-auto")}>
        <ChevronRight size={16} className="inline text-[var(--look-ink-dim)]" aria-hidden="true" />
      </td>
    </tr>
  );
}

interface AppsTableProps {
  items: readonly AppItem[];
  /** With a status picked, an app with several instances lists only the ones that have it. */
  state: AppState | null;
  name: EntityName;
  nowMs: number;
}

/** Every app in one list, with a line for each instance of an app that has several. */
export function AppsTable({ items, state, name, nowMs }: AppsTableProps) {
  const HEAD_CLASS = "px-2 py-2.5 text-start text-sm font-semibold text-[var(--look-ink-dim)]";
  return (
    <Panel testId="apps-table">
      <div className={ROW_COVER.wrapper}>
        <table className="w-full border-collapse max-mobile:block">
          <thead className="border-b border-[var(--look-edge)] max-mobile:sr-only">
            <tr>
              <th className={HEAD_CLASS}>App</th>
              <th className={HEAD_CLASS}>Status</th>
              <th className={HEAD_CLASS}>Last action</th>
              <th className={cn(HEAD_CLASS, "text-end")}>When</th>
              <td />
            </tr>
          </thead>
          <tbody className="max-mobile:block">
            {items.flatMap((item) => [
              <LineRow key={item.appKey} item={item} line={item.line} name={name} nowMs={nowMs} />,
              ...item.instances
                .filter((line) => state === null || line.state === state)
                .map((line) => (
                  <LineRow key={`${item.appKey} ${line.instance}`} item={item} line={line} name={name} nowMs={nowMs} />
                )),
            ])}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
