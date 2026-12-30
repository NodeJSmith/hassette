import { type JobData, triggerJob } from "@/api/endpoints";
import { OpenRow } from "@/components/new-look/open-row";
import { Panel } from "@/components/new-look/panel";
import { Flag, SentenceText } from "@/components/new-look/run-text";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { TriggerIcon } from "@/components/new-look/trigger-icon";
import { useAsyncAction } from "@/hooks/use-async-action";
import { useRunNowFeedback } from "@/hooks/use-run-now-feedback";
import { nextRunAt, whenInSentence } from "@/utils/day-time";
import { parseSourceLocation, pluralize } from "@/utils/format";
import {
  firstSourceLocation,
  type HandlerLine,
  lineIcon,
  lineNotes,
  lineRules,
  lineSentence,
  lineStatus,
} from "@/utils/handler-lines";
import type { EntityName } from "@/utils/run-description";
import { scheduleStatusDisplay } from "@/utils/schedule-status";

interface HandlerLinesProps {
  lines: readonly HandlerLine[];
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

const ROW_CLASS =
  "grid-cols-[38px_minmax(0,1fr)_200px] gap-x-4 gap-y-0.5 px-2 py-[9px] max-mobile:grid-cols-[38px_minmax(0,1fr)]";
const DETAILS_CLASS = "bg-[var(--look-accent-bg)] pe-2 ps-[62px] pb-3 text-[15px] max-mobile:ps-3.5";
const RUN_BUTTON_CLASS =
  "min-h-9 cursor-pointer rounded-lg border border-[var(--look-edge)] bg-[var(--look-panel)] px-[13px] py-1 text-[15px] font-semibold text-[var(--look-ink)] shadow-[var(--look-raise-small)] disabled:cursor-default disabled:opacity-60 max-mobile:min-h-11";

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
      <button
        type="button"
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
      </button>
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
}: Omit<HandlerLinesProps, "lines" | "picked" | "onPick"> & {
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
          className="grid grid-cols-2 gap-x-7 gap-y-2 border-t border-[var(--look-edge)] py-[9px] first:border-t-0 max-mobile:grid-cols-1"
        >
          <div>
            <h4 className="m-0 mb-0.5 text-sm font-semibold">{rule.heading}</h4>
            <ul className="m-0 list-none p-0">
              {rule.subjects.map((subject, at) => (
                <li key={at} className="py-px">
                  <SentenceText sentence={subject} />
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
        <div key={job.job_id} className="flex flex-wrap items-center justify-between gap-x-3.5 gap-y-1 py-1.5">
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

/** One line per handler or job method: its name, what triggers it, and how it's doing. */
export function HandlerLines({ lines, picked, onPick, ...rest }: HandlerLinesProps) {
  const { name, nowMs, allInstances } = rest;
  return (
    <Panel testId="handler-lines">
      {lines.map((line) => {
        const status = lineStatus(line);
        const open = picked === line.method;
        const nextRun = Math.min(...line.jobs.map((job) => job.next_run ?? Infinity));
        const only = allInstances && status.problemInstances.length === 1 ? status.problemInstances[0] : null;
        return (
          <OpenRow
            key={line.method}
            open={open}
            picked
            onToggle={() => onPick(open ? null : line.method)}
            className={ROW_CLASS}
            testId={`handler-line-${line.name}`}
            summary={
              <>
                <TriggerIcon kind={lineIcon(line)} />
                <span className="min-w-0">
                  <span className="block text-[17px] font-semibold">
                    <code className="!bg-transparent !p-0">{line.name}</code>
                  </span>
                  <span className="block text-pretty text-[var(--look-ink-dim)]">
                    <SentenceText sentence={lineSentence(line, name)} />
                    {Number.isFinite(nextRun) && `. Next ${nextRunAt(nextRun, nowMs)}`}
                  </span>
                </span>
                <span className="min-w-0 text-end text-[15px] text-[var(--look-ink-dim)] max-mobile:col-start-2 max-mobile:text-start [&>*]:block max-mobile:[&>*]:me-1.5 max-mobile:[&>*]:inline">
                  {status.failed > 0 && <Flag tone="bad">{pluralize(status.failed, "run")} failed</Flag>}
                  {status.refused > 0 && <Flag tone="warn">{pluralize(status.refused, "call")} refused</Flag>}
                  {only && <span>Only {only}</span>}
                  <span>{status.lastRun === null ? "No runs" : `Ran ${whenInSentence(status.lastRun, nowMs)}`}</span>
                </span>
              </>
            }
          >
            <Details line={line} {...rest} />
          </OpenRow>
        );
      })}
    </Panel>
  );
}
