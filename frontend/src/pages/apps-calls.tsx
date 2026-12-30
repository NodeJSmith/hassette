import { keepPreviousData } from "@tanstack/react-query";
import { useState } from "react";

import { type DeviceCall, type DeviceCalls, getDeviceCalls } from "@/api/endpoints";
import { DayHeading } from "@/components/new-look/new-look-page";
import { Panel } from "@/components/new-look/panel";
import { Row } from "@/components/new-look/row";
import { Called, Flag, HandlerName, SentenceText } from "@/components/new-look/run-text";
import { TriggerIcon } from "@/components/new-look/trigger-icon";
import { useQueryInvalidator } from "@/hooks/use-query-invalidator";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { type TimePreset, useAppStore } from "@/state/store";
import { appDetailPath, executionPath, urlKindFor } from "@/utils/app-routes";
import { dayAndTime } from "@/utils/day-time";
import { type EntityName, isRefused, startIcon, triggerSentence } from "@/utils/run-description";

/** How many calls show before "Show all". */
export const CALLS_SHOWN = 5;
/** The most the server returns in one request. */
const CALLS_LIMIT = 500;

/** The time the listed calls cover, as it reads in their heading. */
const RANGE_HEADING: Record<TimePreset, string> = {
  "since-restart": "since the last restart",
  "1h": "last hour",
  "24h": "last 24 hours",
  "7d": "last 7 days",
};

interface DeviceCallListProps {
  /** Part of a device's friendly name or entity id. */
  search: string;
  /** App display names by app key. */
  appNames: ReadonlyMap<string, string>;
  name: EntityName;
  nowMs: number;
  /** How finished runs refresh the list; the same pace as the grid. */
  refresh: { debounceMs: number; maxWaitMs: number };
}

function heading({ devices }: DeviceCalls, search: string, range: string): string {
  const [device] = devices;
  const what = devices.length === 1 ? (device.name ?? device.id) : `devices matching “${search}”`;
  return `Calls to ${what}, ${range}`;
}

function CallRow({
  entry,
  appName,
  severalDevices,
  name,
  nowMs,
}: {
  entry: DeviceCall;
  appName: string;
  /** Whether the heading leaves open which device, so each row has to say. */
  severalDevices: boolean;
  name: EntityName;
  nowMs: number;
}) {
  const { call, execution, handler } = entry;
  const run = execution && {
    execution,
    trigger_type: entry.trigger_type,
    trigger_label: entry.trigger_label,
    trigger_detail: entry.trigger_detail,
  };
  // "Set the state of" and "deleted" need their object even when the heading has already named it.
  const namesDevice = severalDevices || call.kind !== "call_service";
  const refused = isRefused(call);
  let icon = run ? startIcon(run) : "none";
  if (refused) icon = "warn";
  const href =
    handler && execution?.execution_id
      ? executionPath(call.app_key, urlKindFor(handler.kind), handler.id, execution.execution_id, {
          instance: handler.instance_name,
        })
      : appDetailPath(call.app_key);

  return (
    <Row
      href={href}
      testId="device-call-row"
      icon={<TriggerIcon kind={icon} />}
      title={appName}
      status={
        <>
          {refused && <Flag tone="warn">Refused</Flag>}
          <span>{dayAndTime(call.sent_ts, nowMs)}</span>
        </>
      }
    >
      {handler ? <HandlerName method={handler.handler_method} /> : "A call outside any handler or job"}{" "}
      <Called calls={[namesDevice ? call : { ...call, target: null }]} name={name} />.{" "}
      {run && (
        <>
          <SentenceText sentence={triggerSentence(run, name)} />.
        </>
      )}
    </Row>
  );
}

/** Calls to devices whose name matches, for someone who knows what changed but not which app did it. */
export function DeviceCallList({ search, appNames, name, nowMs, refresh }: DeviceCallListProps) {
  // The search that "Show all" was pressed for, so a new search starts cut short again.
  const [expandedSearch, setExpandedSearch] = useState<string | null>(null);
  const limit = expandedSearch === search ? CALLS_LIMIT : CALLS_SHOWN;
  const timePreset = useAppStore((s) => s.timePreset);
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  const preset = urlWindowParam ?? timePreset;
  const executionCompleted = useAppStore((s) => s.executionCompleted);

  const { data, error } = useScopedQuery(
    queryKeys.deviceCalls.base(search, limit),
    async (since, signal) => ({
      found: await getDeviceCalls(search, since, limit, signal),
      search,
      range: since === null ? "all recorded history" : RANGE_HEADING[preset],
    }),
    { waitForRestartEpoch: false, placeholderData: keepPreviousData },
  );
  useQueryInvalidator(
    executionCompleted,
    (events) => events !== null,
    queryKeys.deviceCalls.prefix(),
    refresh.debounceMs,
    refresh.maxWaitMs,
  );

  if (error) return <DayHeading>Calls to devices couldn't be read.</DayHeading>;
  if (!data || data.found.calls.length === 0) return null;
  const { found } = data;

  return (
    <section data-testid="device-calls">
      <DayHeading>{heading(found, data.search, data.range)}</DayHeading>
      <Panel>
        {found.calls.map((entry) => (
          <CallRow
            key={entry.call.write_id}
            entry={entry}
            appName={appNames.get(entry.call.app_key) ?? entry.call.app_key}
            severalDevices={found.devices.length > 1}
            name={name}
            nowMs={nowMs}
          />
        ))}
        {found.total > found.calls.length && limit < CALLS_LIMIT && (
          <button
            type="button"
            className="min-h-11 w-full cursor-pointer border-t border-[var(--look-line)] ps-[62px] text-start text-[var(--look-accent)]"
            onClick={() => setExpandedSearch(search)}
          >
            {found.total > CALLS_LIMIT
              ? `Show the latest ${CALLS_LIMIT} of ${found.total} calls`
              : `Show all ${found.total} calls`}
          </button>
        )}
      </Panel>
    </section>
  );
}
