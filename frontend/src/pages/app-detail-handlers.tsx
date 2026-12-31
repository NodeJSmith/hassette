import { ChevronRight } from "lucide-react";
import { Fragment, type MouseEvent, type ReactNode, useId } from "react";

import { type AppRun, type JobData, triggerJob } from "@/api/endpoints";
import { Dot } from "@/components/new-look/dot";
import { PILL_CLASS } from "@/components/new-look/new-look-page";
import { Panel } from "@/components/new-look/panel";
import { ROW_COVER } from "@/components/new-look/row";
import { Called, Flag, SentenceText } from "@/components/new-look/run-text";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { Button } from "@/components/ui/button";
import { useAsyncAction } from "@/hooks/use-async-action";
import { useRunNowFeedback } from "@/hooks/use-run-now-feedback";
import { cn } from "@/lib/utils";
import { clockTime, dayAndTime, dayName, nextRunAt } from "@/utils/day-time";
import { parseSourceLocation, pluralize } from "@/utils/format";
import {
  firstSourceLocation,
  type HandlerLine,
  lineNotes,
  lineRules,
  lineSentence,
  type LineStatus,
  lineStatus,
} from "@/utils/handler-lines";
import type { EntityName } from "@/utils/run-description";
import { scheduleStatusDisplay } from "@/utils/schedule-status";
import { endsTextSelection } from "@/utils/text-selection";

interface HandlerLinesProps {
  lines: readonly HandlerLine[];
  /** The newest run of each handler and job, newest first; `undefined` until they're read. */
  lastRuns: readonly AppRun[] | undefined;
  /** The runs couldn't be read. */
  lastRunsFailed: boolean;
  name: EntityName;
  nowMs: number;
  /** The `method` of the picked line, which is open and filters Activity. */
  picked: string | null;
  onPick: (method: string | null) => void;
  /** Whether rows name their instance: the app has several and they're all shown. */
  allInstances: boolean;
  onViewCode: (line: number) => void;
  /** The app's own file, the only one the Code tab shows. */
  filename: string;
}

const DETAILS_CLASS = "px-2 pt-1 pb-3 text-[15px]";
const RUN_BUTTON_CLASS = cn(PILL_CLASS, "min-h-9 font-semibold max-mobile:min-h-11");

function nextRunWords(job: JobData, nowMs: number): string | null {
  if (job.next_run) return `Next run ${nextRunAt(job.next_run, nowMs)}`;
  return scheduleStatusDisplay(job.schedule_status, job.schedule_status_reason)?.text ?? null;
}

/** The `where=` a job checks before each run, which is why a run can be skipped. */
function conditionWords(job: JobData): string | null {
  const condition = job.human_description || job.predicate_description;
  return condition ? `Runs only if ${condition}` : null;
}

function RunNowButton({ jobId, label, instance }: { jobId: number; label: string; instance: string | null }) {
  const { loading, error, run } = useAsyncAction();
  const { startWatching, cancelWatching } = useRunNowFeedback(jobId);
  return (
    <span className="flex flex-col items-end gap-1">
      <Button
        variant="outline"
        size="sm"
        className={RUN_BUTTON_CLASS}
        disabled={loading}
        aria-label={`Run ${label} now`}
        data-testid={`run-now-${jobId}`}
        onClick={() =>
          void run(async () => {
            startWatching();
            try {
              await triggerJob(jobId);
            } catch (err) {
              cancelWatching();
              throw err;
            }
          })
        }
      >
        {loading ? "Running…" : instance ? `Run now on ${instance}` : "Run now"}
      </Button>
      {error && (
        <span className="text-[var(--look-bad)]" role="alert">
          {error}
        </span>
      )}
    </span>
  );
}

function Details({
  line,
  name,
  nowMs,
  allInstances,
  onViewCode,
  filename,
}: Omit<HandlerLinesProps, "lines" | "lastRuns" | "lastRunsFailed" | "picked" | "onPick"> & {
  line: HandlerLine;
}) {
  const location = firstSourceLocation(line);
  const source = location ? parseSourceLocation(location) : null;
  const notes = lineNotes(line);
  return (
    <div className={DETAILS_CLASS} data-testid="handler-details">
      {lineRules(line, name).map((rule, index) => (
        // Rules are derived from the line and never reorder.
        <div
          key={index}
          className="grid grid-cols-2 gap-x-7 gap-y-2 border-t border-[var(--look-edge)] py-[9px] max-mobile:grid-cols-1"
        >
          <div>
            <h4 className="m-0 mb-0.5 text-sm font-semibold">
              {rule.triggers.length > 1 ? "Triggers, any of these" : "Trigger"}
            </h4>
            <ul className="m-0 list-none p-0">
              {rule.triggers.map(({ words, entityId }, at) => (
                <li key={at} className="py-px">
                  <SentenceText sentence={words} />
                  {entityId && (
                    <>
                      {" "}
                      (<code>{entityId}</code>)
                    </>
                  )}
                </li>
              ))}
            </ul>
          </div>
          <div>
            <h4 className="m-0 mb-0.5 text-sm font-semibold">
              {rule.conditions.length > 1 ? "Filters, all must pass" : "Filter"}
            </h4>
            <ul className="m-0 list-none p-0">
              {rule.conditions.length === 0 && <li className="text-[var(--look-ink-dim)]">None</li>}
              {rule.conditions.map((words, at) => (
                <li key={at} className="py-px">
                  <SentenceText sentence={words} />
                </li>
              ))}
            </ul>
          </div>
        </div>
      ))}
      {line.jobs.map((job) => (
        <div
          key={job.job_id}
          className="flex flex-wrap items-center justify-between gap-x-3.5 gap-y-1 border-t border-[var(--look-edge)] py-1.5"
        >
          <span>
            {[
              line.jobs.length > 1 ? job.job_name : null,
              allInstances ? job.instance_name : null,
              nextRunWords(job, nowMs),
              conditionWords(job),
            ]
              .filter(Boolean)
              .join(". ")}
          </span>
          <RunNowButton
            jobId={job.job_id}
            label={allInstances ? `${job.job_name} on ${job.instance_name}` : job.job_name}
            instance={allInstances && line.jobs.length > 1 ? job.instance_name : null}
          />
        </div>
      ))}
      {notes.length > 0 && <p className="m-0 border-t border-[var(--look-edge)] py-[9px]">{notes.join(". ")}.</p>}
      {source && (
        <p className="m-0 flex flex-wrap items-center gap-x-3 border-t border-[var(--look-edge)] pt-[9px]">
          {/* The file's name alone: the whole path is long, and the Code tab shows it. */}
          <code
            title={location}
          >{`${source.filename.split("/").pop()}${source.line === null ? "" : `:${source.line}`}`}</code>
          {source.line !== null && source.filename.split("/").pop() === filename.split("/").pop() && (
            <button type="button" className={TEXT_LINK_CLASS} onClick={() => onViewCode(source.line as number)}>
              View code
            </button>
          )}
        </p>
      )}
    </div>
  );
}

function Problem({ tone, children }: { tone: "bad" | "warn"; children: ReactNode }) {
  return (
    <span className="flex items-baseline gap-2">
      <Dot tone={tone} className="size-[9px]" />
      <Flag tone={tone}>{children}</Flag>
    </span>
  );
}

interface LastRunProps extends Pick<HandlerLinesProps, "name" | "allInstances" | "lastRunsFailed"> {
  status: LineStatus;
  /** Its newest run, once that's read. */
  run: AppRun | undefined;
}

/** What went wrong in the time range, and what the newest run called. */
function LastRun({ status, run, lastRunsFailed, name, allInstances }: LastRunProps) {
  const { failed, refused, allSkipped, lastRun, problemInstances } = status;
  if (lastRun === null) return "No runs";
  if (allSkipped) return "Skipped";
  const only = allInstances && problemInstances.length === 1 ? problemInstances[0] : null;
  let called: ReactNode = null;
  if (lastRunsFailed) called = "Couldn't read the runs";
  else if (run) {
    const { calls, call_count: count } = run;
    called = count > 0 ? <Called calls={calls} callCount={count} name={name} startsLine /> : "No calls";
  }
  return (
    <>
      {failed > 0 && <Problem tone="bad">{pluralize(failed, "run")} failed</Problem>}
      {refused > 0 && <Problem tone="warn">{pluralize(refused, "call")} refused</Problem>}
      {only && <span className="block">Only {only}</span>}
      {/* With failures to report, a list of calls would only bury them. */}
      {failed === 0 && called}
    </>
  );
}

const HEAD_CLASS = "px-2 py-2.5 text-start text-sm font-semibold text-[var(--look-ink-dim)]";
const CELL_CLASS = "px-2 py-[9px] align-baseline max-mobile:p-0";
/** Text sits above the row's button, so it can be selected. */
const TEXT_CLASS = "relative";

/** A name from code that wraps after an underscore rather than in the middle of a word. */
function BreakableName({ name }: { name: string }) {
  return name.split(/(?<=_)/).map((part, index) => (
    // The parts come from one fixed name and never reorder.
    <Fragment key={index}>
      {index > 0 && <wbr />}
      {part}
    </Fragment>
  ));
}

function LineRow({
  line,
  lastRuns,
  picked,
  onPick,
  ...rest
}: Omit<HandlerLinesProps, "lines"> & { line: HandlerLine }) {
  const { name, nowMs } = rest;
  const status = lineStatus(line);
  const run = lastRuns?.find((last) => last.handler.handler_method === line.method);
  // The counts' last run may be a skipped one, later than the run whose calls are shown.
  const lastRun = run?.execution.execution_start_ts ?? status.lastRun;
  const open = picked === line.method;
  const detailsId = useId();
  const nextRun = Math.min(...line.jobs.map((job) => job.next_run ?? Infinity));

  // Clicks on the button, the keyboard's included, come up to the row, so the row handles them all.
  function onClick(event: MouseEvent<HTMLTableRowElement>) {
    if (!endsTextSelection(event)) onPick(open ? null : line.method);
  }

  return (
    <>
      <tr
        className={cn(
          ROW_COVER.row,
          "border-t border-[var(--look-line)] first:border-t-0",
          "max-mobile:grid max-mobile:grid-cols-[minmax(0,1fr)_auto_18px] max-mobile:gap-x-2.5 max-mobile:gap-y-0.5 max-mobile:px-1.5 max-mobile:py-2",
          open ? "bg-[var(--look-accent-bg)]" : "hover:bg-[var(--look-hover)]",
        )}
        data-testid={`handler-line-${line.name}`}
        onClick={onClick}
      >
        <td
          className={cn(
            CELL_CLASS,
            ROW_COVER.firstCell,
            "w-[24%] [overflow-wrap:anywhere] max-mobile:w-auto max-mobile:col-span-2",
          )}
        >
          <button
            type="button"
            className={ROW_COVER.cover}
            aria-label={line.name}
            aria-expanded={open}
            aria-controls={open ? detailsId : undefined}
          />
          <span className={cn(TEXT_CLASS, "font-semibold")}>
            <BreakableName name={line.name} />
          </span>
        </td>
        <td
          className={cn(
            CELL_CLASS,
            "w-[34%] text-pretty text-[var(--look-ink-dim)] max-mobile:col-span-full max-mobile:row-start-2 max-mobile:w-auto",
          )}
        >
          <span className={TEXT_CLASS}>
            <SentenceText sentence={lineSentence(line, name)} />
          </span>
          {Number.isFinite(nextRun) && (
            <span className="block">
              <span className={TEXT_CLASS}>Next {nextRunAt(nextRun, nowMs)}</span>
            </span>
          )}
        </td>
        <td className={cn(CELL_CLASS, "text-[var(--look-ink-dim)] max-mobile:row-start-3")}>
          <span className={cn(TEXT_CLASS, "block w-fit")}>
            <LastRun status={status} run={run} {...rest} />
          </span>
        </td>
        <td
          className={cn(
            CELL_CLASS,
            "text-end whitespace-nowrap text-[var(--look-ink-dim)] max-mobile:col-span-2 max-mobile:col-start-2 max-mobile:row-start-3",
          )}
        >
          {status.lastRun !== null && lastRun !== null && (
            <span className={TEXT_CLASS}>
              {dayName(lastRun, nowMs) === "Today" ? clockTime(lastRun) : dayAndTime(lastRun, nowMs)}
            </span>
          )}
        </td>
        <td className={cn(CELL_CLASS, "w-[26px] max-mobile:col-start-3 max-mobile:row-start-1 max-mobile:w-auto")}>
          <ChevronRight
            size={16}
            className={cn("inline text-[var(--look-ink-dim)]", open && "rotate-90")}
            aria-hidden="true"
          />
        </td>
      </tr>
      {open && (
        <tr id={detailsId} className="bg-[var(--look-accent-bg)] max-mobile:block">
          <td colSpan={5} className="p-0 max-mobile:block">
            <Details line={line} {...rest} />
          </td>
        </tr>
      )}
    </>
  );
}

/** Every handler and job of the app: what triggers it, and what its last run did. */
export function HandlerLines({ lines, ...rest }: HandlerLinesProps) {
  return (
    <Panel testId="handler-lines">
      <div className={ROW_COVER.wrapper}>
        <table className="w-full border-collapse max-mobile:block">
          <thead className="border-b border-[var(--look-edge)] max-mobile:sr-only">
            <tr>
              <th className={HEAD_CLASS}>Handler or job</th>
              <th className={HEAD_CLASS}>Trigger</th>
              <th className={HEAD_CLASS}>Last run</th>
              <th className={cn(HEAD_CLASS, "text-end")}>When</th>
              <td />
            </tr>
          </thead>
          <tbody className="max-mobile:block">
            {lines.map((line) => (
              <LineRow key={line.method} line={line} {...rest} />
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
