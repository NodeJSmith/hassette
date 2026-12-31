import type { ReactNode } from "react";
import { Link } from "wouter";

import { ChevronCell, CLICKABLE, ClickableTable } from "@/components/new-look/clickable-table";
import { Dot, type DotTone } from "@/components/new-look/dot";
import { Panel } from "@/components/new-look/panel";
import { useRowLink } from "@/components/new-look/row";
import { Called, Flag, HandlerName, SentenceText } from "@/components/new-look/run-text";
import { cn } from "@/lib/utils";
import { LEFT_OUT } from "@/utils/app-data";
import { clockTime, dayName, listTime, whenInSentence } from "@/utils/day-time";
import { nameList } from "@/utils/format";
import { calledParts, type EntityName, isFailedRun, sentenceText, triggerSentence } from "@/utils/run-description";

import { type AppItem, type AppLine, type AppState, type Problem, type ProblemDetail, problemTone } from "./apps-model";

/** What the last action column says about a problem. The whole message is a click away, on the page the row opens. */
function problemText(detail: ProblemDetail, name: EntityName): ReactNode {
  switch (detail.kind) {
    case "needs_restart":
      return "Restart Hassette to recover";
    case "blocked":
      return detail.reason;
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

interface LineProps {
  line: AppLine;
  name: EntityName;
  nowMs: number;
  /** Some runs may not have been recorded, so an app with none can't be said to have had none. */
  mayBeMissing: boolean;
}

/** What a line's app or instance did last. */
function LastAction({ line, name, nowMs, mayBeMissing }: LineProps) {
  const { problem, run, runUnknown, state, earlier } = line;
  if (problem) return problemText(problem.detail, name);
  if (state === "stopped") {
    const before = earlier.length > 0 ? `Earlier, ${nameList(earlier)}` : null;
    if (!line.leftOut) return before;
    return (
      <>
        <SentenceText sentence={LEFT_OUT} />
        {before && `. ${before}`}
      </>
    );
  }
  if (!run) {
    if (runUnknown) return "Couldn't read the runs";
    return mayBeMissing ? "No runs found" : "No runs";
  }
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

function lineSearchText({ problem, run, leftOut }: AppLine, name: EntityName): string {
  const parts = [problem ? problemSearchText(problem, name) : "", leftOut ? sentenceText(LEFT_OUT) : ""];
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
  return [item.name, item.appKey, item.className, ...item.instanceNames, ...lines].join(" ").toLowerCase();
}

const STATE_TONES: Record<AppState, DotTone> = { problems: "bad", running: "good", stopped: "idle" };

function LineRow({ item, line, ...rest }: LineProps & { item: AppItem }) {
  const { link, onRowClick } = useRowLink();
  const isInstance = line.instance !== null;
  // An app's own line above its instances' lines: it counts them and takes their worst color.
  const isGroup = !isInstance && item.instances.length > 0;
  const tone = isGroup ? problemTone(item) : (line.problem?.tone ?? null);
  const flags = line.problem?.flags ?? [];
  const at = actionTime(line);
  const title = line.instance ?? item.name;
  return (
    <tr
      className={cn(
        CLICKABLE.row,
        "hover:bg-[var(--look-hover)]",
        !isInstance && "border-t border-[var(--look-line)] first:border-t-0",
      )}
      data-testid={isInstance ? `app-row-${item.appKey}-${line.instance}` : `app-row-${item.appKey}`}
      onClick={onRowClick}
    >
      <td className={cn(CLICKABLE.cell, CLICKABLE.firstCell, "w-[26%]", isInstance && "ps-7 max-mobile:ps-5")}>
        <Link
          ref={link}
          href={line.href}
          aria-label={isInstance ? `${item.name}, ${line.instance}` : item.name}
          className={CLICKABLE.cover}
        />
        <span className={cn(CLICKABLE.text, !isInstance && "font-semibold")}>{title}</span>
      </td>
      <td className={cn(CLICKABLE.cell, "w-[19%] max-mobile:w-auto")}>
        <span className="flex items-baseline gap-2">
          <Dot tone={tone ?? STATE_TONES[line.state]} className="size-[9px]" />
          <span className={cn(CLICKABLE.text, line.state === "stopped" && "text-[var(--look-ink-dim)]")}>
            {/* Flags take the label's place, except beside a count of instances. */}
            {(flags.length === 0 || isGroup) && (tone ? <Flag tone={tone}>{line.label}</Flag> : line.label)}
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
          CLICKABLE.cell,
          "text-[var(--look-ink-dim)] max-mobile:col-start-1 max-mobile:row-start-2",
          isInstance && "max-mobile:ps-5",
        )}
      >
        {(!isGroup || line.problem || line.leftOut) && (
          <span className={CLICKABLE.text}>
            <LastAction line={line} {...rest} />
          </span>
        )}
      </td>
      <td
        className={cn(
          CLICKABLE.cell,
          "text-end whitespace-nowrap text-[var(--look-ink-dim)] max-mobile:col-span-2 max-mobile:col-start-2 max-mobile:row-start-2",
        )}
      >
        {at !== null && <span className={CLICKABLE.text}>{listTime(at, rest.nowMs)}</span>}
      </td>
      <ChevronCell />
    </tr>
  );
}

interface AppsTableProps extends Omit<LineProps, "line"> {
  items: readonly AppItem[];
  /** With a status picked, an app with several instances lists only the ones that have it. */
  state: AppState | null;
}

/** Every app in one list, with a line for each instance of an app that has several. */
export function AppsTable({ items, state, ...rest }: AppsTableProps) {
  return (
    <Panel testId="apps-table">
      <ClickableTable heads={["App", "Status", "Last action", "When"]}>
        {items.flatMap((item) => [
          <LineRow key={item.appKey} item={item} line={item.line} {...rest} />,
          ...item.instances
            .filter((line) => state === null || line.state === state)
            .map((line) => <LineRow key={`${item.appKey} ${line.instance}`} item={item} line={line} {...rest} />),
        ])}
      </ClickableTable>
    </Panel>
  );
}
