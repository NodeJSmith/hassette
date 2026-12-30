import { useEffect, useRef, useState } from "react";

import type { DiagnosticsHistory } from "@/api/endpoints";
import { Dot } from "@/components/new-look/dot";
import { LogsAroundLink } from "@/components/new-look/logs-around-link";
import { DayHeading } from "@/components/new-look/new-look-page";
import { OpenRow } from "@/components/new-look/open-row";
import { NothingMatches, Panel } from "@/components/new-look/panel";
import { cn } from "@/lib/utils";
import { clockTime, dayAndTime, dayLabel } from "@/utils/day-time";
import { nameList } from "@/utils/format";

import { type ActivityEntry, freezeEntry } from "./activity-model";
import type { Burst, CounterRow } from "./counters-model";
import { EventRows, ShowMore } from "./event-list";
import { type Part, PART_NAMES } from "./parts";
import { freezeText } from "./words";

const PAGE_SIZE = 10;
const FREEZES_PART: Part = "Events and handlers";
const ROW_CLASS = "grid-cols-[10px_minmax(0,1fr)_auto] gap-x-3.5 px-2 py-[9px]";
const INNER_CLASS = "ps-8 pe-2 pb-3.5 text-[15px]";
const SUBHEAD_CLASS = "mt-3 mb-0.5 font-[family-name:var(--look-font)] text-[15px] font-semibold";

interface RowSummaryProps {
  name: string;
  when: string;
  count: number;
  /** A count above zero means something was lost or failed. */
  amber: boolean;
}

function RowSummary({ name, when, count, amber }: RowSummaryProps) {
  let countClass = count === 0 ? "text-[var(--look-ink-dim)]" : "";
  if (amber) countClass = "font-semibold text-[var(--look-warn)]";
  return (
    <>
      <Dot tone={amber ? "warn" : "idle"} className="mt-2" />
      <span className="min-w-0">
        <span className="block text-[17px] font-semibold">{name}</span>
        {when && <span className="block text-[15px] text-[var(--look-ink-dim)]">{when}</span>}
      </span>
      <span className={cn("text-end tabular-nums", countClass)}>{count.toLocaleString("en-US")}</span>
    </>
  );
}

/** "Today, 2:40 PM to 2:45 PM", or the two ends with their days when they differ. */
function span(firstTs: number, lastTs: number, nowMs: number): string {
  const [from, to] = [clockTime(firstTs), clockTime(lastTs)];
  const day = dayLabel(firstTs, nowMs);
  if (day !== dayLabel(lastTs, nowMs)) return `${dayAndTime(firstTs, nowMs)} to ${dayAndTime(lastTs, nowMs)}`;
  return from === to ? `${day}, ${from}` : `${day}, ${from} to ${to}`;
}

/** These rows have no column for who, so one an app caused names it in its text. */
function namedInText(entry: ActivityEntry, appKey: string | null | undefined): ActivityEntry {
  return appKey ? { ...entry, text: `${entry.text}, in ${entry.who}` } : entry;
}

function Bursts({ bursts, nowMs }: { bursts: Burst[]; nowMs: number }) {
  const [shown, setShown] = useState(PAGE_SIZE);
  return (
    <>
      <h4 className={SUBHEAD_CLASS}>When</h4>
      <ul className="m-0 max-w-[560px] list-none p-0">
        {bursts.slice(0, shown).map((burst) => (
          <li key={burst.firstTs} className="flex justify-between gap-4 py-0.5">
            <span className="flex flex-wrap gap-x-3.5">
              {span(burst.firstTs, burst.lastTs, nowMs)}
              <LogsAroundLink at={burst.firstTs} />
            </span>
            <span className="shrink-0 tabular-nums">{burst.count.toLocaleString("en-US")}</span>
          </li>
        ))}
      </ul>
      <ShowMore hidden={bursts.length - shown} pageSize={PAGE_SIZE} onClick={() => setShown(shown + PAGE_SIZE)} />
    </>
  );
}

function CountRow({ row, open, onToggle, nowMs }: CountRowProps) {
  const when = row.firstTs !== null && row.lastTs !== null ? span(row.firstTs, row.lastTs, nowMs) : "";
  return (
    <OpenRow
      open={open}
      onToggle={onToggle}
      testId="diag-counter"
      className={ROW_CLASS}
      summary={<RowSummary name={row.name} when={when} count={row.count} amber={row.count > 0} />}
    >
      <div className={INNER_CLASS}>
        <p className="m-0">{row.meaning}</p>
        {(row.reasons.length > 1 || row.count > 0) && (
          <>
            <h4 className={SUBHEAD_CLASS}>Reasons</h4>
            <ul className="m-0 max-w-[560px] list-none p-0">
              {row.reasons.map(({ reason, count }) => (
                <li
                  key={reason}
                  className={cn("flex justify-between gap-4 py-0.5", count === 0 && "text-[var(--look-ink-dim)]")}
                >
                  <span>{reason}</span>
                  <span className="shrink-0 tabular-nums">{count.toLocaleString("en-US")}</span>
                </li>
              ))}
            </ul>
          </>
        )}
        {row.bursts.length > 0 && <Bursts bursts={row.bursts} nowMs={nowMs} />}
      </div>
    </OpenRow>
  );
}

interface CountRowProps {
  row: CounterRow;
  open: boolean;
  onToggle: () => void;
  nowMs: number;
}

interface FreezeRowProps {
  history: DiagnosticsHistory;
  appName: (appKey: string) => string;
  open: boolean;
  onToggle: () => void;
  nowMs: number;
}

/** A freeze only made things late, so this row is never amber. */
function FreezeRow({ history, appName, open, onToggle, nowMs }: FreezeRowProps) {
  const [shown, setShown] = useState(PAGE_SIZE);
  const { freezes, freeze_count: count } = history;
  const longest = Math.max(0, ...freezes.map((freeze) => freeze.duration_seconds ?? 0));
  const lastDay = freezes.length ? dayLabel(freezes[0].ts, nowMs) : "";
  // The list is capped, so past the cap the longest is only known among the ones listed.
  const longestOf = count > freezes.length ? `Longest of the newest ${freezes.length}` : "Longest";
  const when = freezes.length
    ? `${longestOf} ${freezeText(longest)}, last at ${clockTime(freezes[0].ts)}${lastDay === "Today" ? "" : `, ${lastDay}`}`
    : "";

  return (
    <OpenRow
      open={open}
      onToggle={onToggle}
      testId="diag-freezes"
      className={ROW_CLASS}
      summary={<RowSummary name="Freezes" when={when} count={count} amber={false} />}
    >
      <div className={INNER_CLASS}>
        <p className="m-0 mb-2">One slow piece of code held up everything else for a moment.</p>
        {count > freezes.length && (
          <p className="m-0 mb-2 text-[var(--look-ink-dim)]">Only the newest {freezes.length} are listed.</p>
        )}
        <EventRows
          unnamed
          entries={freezes.slice(0, shown).map((freeze) => namedInText(freezeEntry(freeze, appName), freeze.app_key))}
          withDay={(ts) => dayLabel(ts, nowMs)}
        />
        <ShowMore hidden={freezes.length - shown} pageSize={PAGE_SIZE} onClick={() => setShown(shown + PAGE_SIZE)} />
      </div>
    </OpenRow>
  );
}

interface DetailsTabProps {
  rows: CounterRow[] | undefined;
  history: DiagnosticsHistory | undefined;
  /** The time range, as a sentence says it. */
  range: string;
  /** Why the counts couldn't be fetched. */
  error: string | null;
  appName: (appKey: string) => string;
  /** Why the freezes, which come with the history, couldn't be fetched. */
  freezesError: string | null;
  /** The part to scroll to, from "See its counters". */
  focusPart: string | null;
  nowMs: number;
}

function sectionId(part: Part): string {
  return `counters-${part.replace(/ /g, "-")}`;
}

/** What Hassette lost or failed to do, under the parts Overview lists, counters at zero included. */
export function DetailsTab(props: DetailsTabProps) {
  const { rows, history, range, error, appName, freezesError, focusPart, nowMs } = props;
  const [open, setOpen] = useState<string | null>(null);
  const scrolled = useRef(false);
  const ready = rows !== undefined;
  useEffect(() => {
    const part = PART_NAMES.find((name) => name === focusPart);
    if (!ready || !part || scrolled.current) return;
    scrolled.current = true;
    document.getElementById(sectionId(part))?.scrollIntoView({ block: "center" });
  }, [ready, focusPart]);

  // Freezes come with the history, so they're still shown when only the counts are missing.
  if (rows === undefined && !history) {
    return (
      <div className="mt-[18px]">
        <NothingMatches>{error ?? "Loading the counts…"}</NothingMatches>
      </div>
    );
  }

  const toggle = (key: string) => () => setOpen(open === key ? null : key);
  const sections = PART_NAMES.map((part) => ({
    part,
    rows: (rows ?? []).filter((row) => row.part === part),
    hasFreezeRow: part === FREEZES_PART && (history !== undefined || freezesError !== null),
  }));
  const counted = sections.filter((section) => section.rows.length > 0 || section.hasFreezeRow);
  const without = sections.filter((section) => !counted.includes(section)).map((section) => section.part);

  return (
    <>
      {rows === undefined ? (
        <div className="mt-[18px]">
          <NothingMatches>{error ?? "Loading the counts…"}</NothingMatches>
        </div>
      ) : (
        <p className="mt-[18px] mb-0 text-[15px] text-[var(--look-ink-dim)]">
          What Hassette counted about itself {range}. Amber means something was lost or failed.
        </p>
      )}
      {counted.map((section) => (
        <section key={section.part} id={sectionId(section.part)}>
          <DayHeading>{section.part}</DayHeading>
          <Panel>
            {section.hasFreezeRow && !history && (
              <p className="m-0 px-2 py-3 text-[15px] text-[var(--look-ink-dim)]">{freezesError}</p>
            )}
            {section.hasFreezeRow && history && (
              <FreezeRow
                history={history}
                appName={appName}
                open={open === "freezes"}
                onToggle={toggle("freezes")}
                nowMs={nowMs}
              />
            )}
            {section.rows.map((row) => (
              <CountRow
                key={row.name}
                row={row}
                open={open === `${row.part} ${row.name}`}
                onToggle={toggle(`${row.part} ${row.name}`)}
                nowMs={nowMs}
              />
            ))}
          </Panel>
        </section>
      ))}
      {rows !== undefined && without.length > 0 && (
        <p className="mt-[18px] mb-0 text-[15px] text-[var(--look-ink-dim)]">
          {nameList(without)} {without.length === 1 ? "has" : "have"} no counters.
        </p>
      )}
    </>
  );
}
