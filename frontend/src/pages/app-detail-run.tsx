/** What opens under an Activity row: a run's trigger, what it logged and its calls, or a near miss's filter. */

import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";

import { type ApiWrite, getExecutionDetail, type LogEntry } from "@/api/endpoints";
import { LogsAroundLink } from "@/components/new-look/logs-around-link";
import { Entity, refusalReason, SentenceText } from "@/components/new-look/run-text";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { Traceback } from "@/components/new-look/traceback";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { clockTimeSeconds } from "@/utils/day-time";
import { MS_PER_SECOND, pluralize } from "@/utils/format";
import { LOG_LEVELS } from "@/utils/log-levels";
import { callTargets, type EntityName, isRefused, type RunCause, triggerSentence } from "@/utils/run-description";

import type { MissEntry, RunEntry } from "./app-detail-activity-model";

/** How many calls, and entities under one call, an opened run shows before "Show N more". */
const CALLS_SHOWN = 8;
const TARGETS_SHOWN = 5;
/** Log lines are saved in batches, so an opened run this new is asked again until they've had time to land. */
const SETTLING_SECONDS = 30;
const SETTLING_REFETCH_MS = 3000;

/**
 * Lines up what opens under an Activity row with the row's text. It's the row's padding, its columns before the text and
 * the gaps after them: 8 + 108 + 14 + 14 + 14 px, and on a phone 8 + 10 + 10 px.
 */
export const OPENED_INDENT = "ms-[158px] max-mobile:ms-[28px]";
const OPENED_CLASS =
  "grid grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)] gap-x-9 gap-y-5 pt-1 pb-[22px] pe-2 text-sm max-mobile:grid-cols-1";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="[&+&]:mt-4">
      <h4 className="m-0 mb-[5px] text-sm font-semibold">{title}</h4>
      {children}
    </section>
  );
}

const Line = ({ children }: { children: ReactNode }) => <p className="m-0 py-0.5">{children}</p>;
const Nothing = ({ children }: { children: ReactNode }) => (
  <p className="m-0 py-0.5 text-[var(--look-ink-dim)]">{children}</p>
);

/** The items, cut short with a button that shows the rest in place. A single hidden item is just shown. */
function Shortened({ items, limit }: { items: ReactNode[]; limit: number }) {
  const [all, setAll] = useState(false);
  const hidden = items.length - limit;
  if (all || hidden < 2) return <>{items}</>;
  return (
    <>
      {items.slice(0, limit)}
      <button
        type="button"
        className={cn(TEXT_LINK_CLASS, "block min-h-8 text-start max-mobile:min-h-11")}
        onClick={() => setAll(true)}
      >
        Show {hidden} more
      </button>
    </>
  );
}

function outcomeWords(call: ApiWrite): string {
  if (call.outcome === "success") {
    const ms = call.resolved_ts ? Math.round((call.resolved_ts - call.sent_ts) * 1000) : null;
    return ms === null ? "Accepted" : `Accepted, ${ms} ms`;
  }
  if (call.outcome === "pending") return "Waiting";
  if (call.outcome === "rejected") return "Refused";
  return refusalReason(call);
}

function CallLine({ call, name }: { call: ApiWrite; name: EntityName }) {
  const refused = isRefused(call);
  const targets = callTargets(call, name).map((target) => (
    <span key={target} className="block">
      <Entity>{target}</Entity>
    </span>
  ));
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3.5 border-t border-[var(--look-line)] py-1.5">
      <span className="font-mono">{call.operation ?? call.kind.split("_").join(" ")}</span>
      <span
        className={cn(
          call.outcome === "success" && "text-[var(--look-good)]",
          refused && "font-semibold text-[var(--look-warn)]",
          !refused && call.outcome !== "success" && "text-[var(--look-ink-dim)]",
        )}
      >
        {outcomeWords(call)}
      </span>
      {targets.length > 0 && (
        <span className="col-span-full flex gap-1.5 text-[15px] text-[var(--look-ink-dim)]">
          <span>on</span>
          <span>
            <Shortened items={targets} limit={TARGETS_SHOWN} />
          </span>
        </span>
      )}
      {refused && call.outcome === "rejected" && (
        <span className="col-span-full text-[var(--look-warn)]">{refusalReason(call)}</span>
      )}
    </div>
  );
}

/** Refused calls come first. */
function Calls({ calls, total, name }: { calls: ApiWrite[]; total: number; name: EntityName }) {
  if (total === 0) return <Nothing>None.</Nothing>;
  if (calls.length === 0) return <Nothing>{pluralize(total, "call")}, no longer recorded.</Nothing>;
  const ordered = [...calls].sort((a, b) => Number(isRefused(b)) - Number(isRefused(a)));
  return (
    <>
      <Shortened
        items={ordered.map((call) => (
          <CallLine key={call.write_id} call={call} name={name} />
        ))}
        limit={CALLS_SHOWN}
      />
      {total > calls.length && (
        <Nothing>And {pluralize(total - calls.length, "more call")} not kept in this list.</Nothing>
      )}
    </>
  );
}

function LoggedLine({ entry }: { entry: LogEntry }) {
  const level = LOG_LEVELS[entry.level];
  return (
    <div className="py-0.5">
      <span className="text-[var(--look-ink-dim)]">{clockTimeSeconds(entry.timestamp)}</span>{" "}
      {entry.level !== "INFO" && (
        <span className={cn(entry.level !== "DEBUG" && "font-semibold", level.textClass)}>{level.word} </span>
      )}
      {entry.message}
      {entry.stack && <Traceback text={entry.stack} />}
      {entry.exc_info && <Traceback text={entry.exc_info} />}
    </div>
  );
}

interface OpenedRunProps {
  entry: RunEntry;
  name: EntityName;
  /** The attribute its handler watches, if it watches one. */
  attribute: string | null;
  /** The address that reopens this run, for the way back from Logs. */
  from: string;
}

export function OpenedRun({ entry, name, attribute, from }: OpenedRunProps) {
  const { execution, calls, call_count: total } = entry.run;
  const id = execution.execution_id;
  const endedAt = execution.execution_start_ts + execution.duration_ms / MS_PER_SECOND;
  const detail = useQuery({
    queryKey: queryKeys.executionDetail(id ?? ""),
    queryFn: ({ signal }) => getExecutionDetail(id ?? "", signal),
    enabled: Boolean(id),
    // Counted from when the run ended, since its last lines are written then.
    refetchInterval: () => (Date.now() / MS_PER_SECOND - endedAt < SETTLING_SECONDS ? SETTLING_REFETCH_MS : false),
  });
  const lines = [...(detail.data?.logs ?? [])].sort((a, b) => a.timestamp - b.timestamp);
  // A traceback the run recorded but no log line carries, such as one whose lines have aged out.
  const traceback = execution.error_traceback;
  const showTraceback = traceback && !lines.some((line) => line.exc_info);
  // Some failures are recorded with a message and no traceback, which would be lost once their log lines age out.
  const message =
    !traceback && execution.error_message
      ? [execution.error_type, execution.error_message].filter(Boolean).join(": ")
      : null;

  let logs: ReactNode;
  if (detail.isLoading) logs = <Nothing>Loading…</Nothing>;
  else if (lines.length > 0) logs = lines.map((line) => <LoggedLine key={line.id} entry={line} />);
  else if (detail.isError) logs = <Nothing>Couldn't read the logs.</Nothing>;
  else logs = <Nothing>{detail.data?.retention_expired ? "No longer kept." : "Nothing."}</Nothing>;

  // A traceback or stack needs the whole width, so its logs go under both columns.
  const wideLogs = showTraceback || lines.some((line) => line.stack || line.exc_info);
  const logSection = (
    <Section title="Logs">
      {logs}
      {detail.data?.logs_truncated && <Nothing>Some lines aren&rsquo;t shown.</Nothing>}
      {showTraceback && <Traceback text={traceback} />}
      {message && <Line>{message}</Line>}
      <p className="m-0 pt-1">
        <LogsAroundLink at={execution.execution_start_ts} executionId={id} from={from} />
      </p>
    </Section>
  );

  return (
    <div className={OPENED_CLASS} data-testid="opened-run">
      <div>
        <Section title="Trigger">
          <Line>
            <SentenceText sentence={triggerSentence(entry.run, name, attribute)} />
          </Line>
        </Section>
        {!wideLogs && logSection}
      </div>
      <div>
        <Section title="Calls to Home Assistant">
          <Calls calls={calls} total={total} name={name} />
        </Section>
      </div>
      {wideLogs && <div className="col-span-full">{logSection}</div>}
    </div>
  );
}

/** Why an event that matched didn't run the handler. */
function missReason(filter: string | null | undefined): ReactNode {
  if (!filter) return "A filter stopped it.";
  if (/^[A-Za-z_]\w*$/.test(filter)) {
    return (
      <>
        <code>{filter}</code> was False
      </>
    );
  }
  return (
    <>
      Not met: <code>{filter}</code>
    </>
  );
}

interface OpenedMissProps {
  entry: MissEntry;
  name: EntityName;
  attribute: string | null;
}

export function OpenedMiss({ entry, name, attribute }: OpenedMissProps) {
  const { miss } = entry;
  // A near miss has no run, so its event is put into words as a run's trigger would be.
  const cause: RunCause = { execution: { kind: "handler", trigger: miss.trigger } };
  return (
    <div className={OPENED_CLASS} data-testid="opened-miss">
      <div>
        <Section title="Trigger">
          <Line>
            <SentenceText sentence={triggerSentence(cause, name, attribute)} />
          </Line>
          {miss.count > 1 && (
            <Nothing>
              {miss.count} times between {clockTimeSeconds(miss.first_ts)} and {clockTimeSeconds(miss.last_ts)}. This is
              the last one.
            </Nothing>
          )}
        </Section>
      </div>
      <div>
        <Section title="Filter">
          <Line>{missReason(miss.filter)}</Line>
        </Section>
      </div>
    </div>
  );
}
