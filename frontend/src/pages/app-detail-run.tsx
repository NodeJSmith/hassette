/** What opens under an Activity row: a run's trigger, what it logged and its calls, or a near miss's filter. */

import { useQueries } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";

import { type ApiWrite, getExecutionDetail, type LogEntry } from "@/api/endpoints";
import { LogsAroundLink } from "@/components/new-look/logs-around-link";
import { Device, refusalReason, SentenceText } from "@/components/new-look/run-text";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { Traceback } from "@/components/new-look/traceback";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { clockTimeSeconds } from "@/utils/day-time";
import { MS_PER_SECOND, pluralize } from "@/utils/format";
import { callDevices, type EntityName, isRefused, type RunCause, triggerSentence } from "@/utils/run-description";

import { type MissEntry, type RunEntry, runKey } from "./app-detail-activity-model";

/** How many calls, and devices under one call, an opened run shows before "Show N more". */
const CALLS_SHOWN = 8;
const DEVICES_SHOWN = 5;
/** How many of a group's quick repeats have their logs fetched. */
const LOGGED_REPEATS = 10;
/** Log lines are saved in batches, so an opened run this new is asked again until they've had time to land. */
const SETTLING_SECONDS = 30;
const SETTLING_REFETCH_MS = 3000;

const OPENED_CLASS =
  "grid grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)] gap-x-9 gap-y-5 pt-1 pb-[22px] ps-[208px] pe-2 text-sm max-mobile:grid-cols-1 max-mobile:ps-[42px]";

const LEVEL_WORDS: Record<string, { text: string; className: string }> = {
  WARNING: { text: "Warning", className: "font-semibold text-[var(--look-warn)]" },
  ERROR: { text: "Error", className: "font-semibold text-[var(--look-bad)]" },
  CRITICAL: { text: "Error", className: "font-semibold text-[var(--look-bad)]" },
  DEBUG: { text: "Debug", className: "text-[var(--look-ink-dim)]" },
};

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
  const devices = callDevices(call, name).map((device) => (
    <span key={device} className="block">
      <Device>{device}</Device>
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
      <span className="col-span-full flex gap-1.5 text-[15px] text-[var(--look-ink-dim)]">
        {devices.length > 0 ? (
          <>
            <span>on</span>
            <span>
              <Shortened items={devices} limit={DEVICES_SHOWN} />
            </span>
          </>
        ) : (
          "No device"
        )}
      </span>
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
  const level = LEVEL_WORDS[entry.level];
  return (
    <div className="py-0.5">
      <span className="text-[var(--look-ink-dim)]">{clockTimeSeconds(entry.timestamp)}</span>{" "}
      {level && <span className={level.className}>{level.text} </span>}
      {entry.message}
      {entry.exc_info && <Traceback text={entry.exc_info} />}
    </div>
  );
}

interface OpenedRunProps {
  runs: RunEntry[];
  name: EntityName;
  /** The address that reopens this run, for the way back from Logs. */
  from: string;
}

export function OpenedRun({ runs, name, from }: OpenedRunProps) {
  const logged = runs.slice(0, LOGGED_REPEATS).filter((entry) => entry.run.execution.execution_id);
  const details = useQueries({
    queries: logged.map((entry) => {
      const id = entry.run.execution.execution_id as string;
      return {
        queryKey: queryKeys.executionDetail(id),
        queryFn: ({ signal }: { signal: AbortSignal }) => getExecutionDetail(id, signal),
        refetchInterval: () =>
          // Counted from when the run ended, since its last lines are written then.
          Date.now() / MS_PER_SECOND -
            (entry.run.execution.execution_start_ts + entry.run.execution.duration_ms / MS_PER_SECOND) <
          SETTLING_SECONDS
            ? SETTLING_REFETCH_MS
            : false,
      };
    }),
  });
  const [newest] = runs;
  const { execution } = newest.run;
  const calls = runs.flatMap((entry) => entry.run.calls);
  const total = runs.reduce((sum, entry) => sum + entry.run.call_count, 0);
  const lines = details.flatMap((query) => query.data?.logs ?? []).sort((a, b) => a.timestamp - b.timestamp);
  const loading = details.some((query) => query.isPending);
  const failed = details.some((query) => query.isError);
  const expired = details.some((query) => query.data?.retention_expired);
  const truncated = details.some((query) => query.data?.logs_truncated);
  // A traceback the run recorded but no log line carries, such as one whose lines have aged out.
  const traceback = execution.error_traceback;
  const showTraceback = traceback && !lines.some((line) => line.exc_info);
  // Some failures are recorded with a message and no traceback, which would be lost once their log lines age out.
  const message =
    !traceback && execution.error_message
      ? [execution.error_type, execution.error_message].filter(Boolean).join(": ")
      : null;

  let logs: ReactNode;
  if (loading) logs = <Nothing>Loading…</Nothing>;
  else if (lines.length > 0) logs = lines.map((line) => <LoggedLine key={line.id} entry={line} />);
  else if (failed) logs = <Nothing>Couldn't read the logs.</Nothing>;
  else logs = <Nothing>{expired ? "No longer kept." : "Nothing."}</Nothing>;

  // A traceback needs the whole width, so its logs go under both columns.
  const wideLogs = showTraceback || lines.some((line) => line.exc_info);
  const logSection = (
    <Section title="Logs">
      {logs}
      {runs.length > logged.length && (
        <Nothing>
          Logs of the newest {logged.length} of {runs.length} runs.
        </Nothing>
      )}
      {truncated && <Nothing>There are more lines than are shown here.</Nothing>}
      {!loading && failed && lines.length > 0 && <Nothing>Some logs couldn't be read.</Nothing>}
      {showTraceback && <Traceback text={traceback} />}
      {message && <Line>{message}</Line>}
      <p className="m-0 pt-1">
        <LogsAroundLink at={execution.execution_start_ts} executionId={execution.execution_id} from={from} />
      </p>
    </Section>
  );

  return (
    <div className={OPENED_CLASS} data-testid="opened-run">
      <div>
        <Section title={runs.length > 1 ? "Triggers" : "Trigger"}>
          {runs.map((entry) => (
            <Line key={runKey(entry.run)}>
              <SentenceText sentence={triggerSentence(entry.run, name)} />
              {runs.length > 1 && (
                <span className="text-[var(--look-ink-dim)]">
                  {" "}
                  at {clockTimeSeconds(entry.run.execution.execution_start_ts)}
                </span>
              )}
            </Line>
          ))}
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

export function OpenedMiss({ entry, name }: { entry: MissEntry; name: EntityName }) {
  const { miss } = entry;
  // A near miss has no run, so its event is put into words as a run's trigger would be.
  const cause: RunCause = { execution: { kind: "handler", trigger: miss.trigger } };
  return (
    <div className={OPENED_CLASS} data-testid="opened-miss">
      <div>
        <Section title="Trigger">
          <Line>
            <SentenceText sentence={triggerSentence(cause, name)} />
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
