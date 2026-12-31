import { useState } from "react";

import { activityEntries } from "@/components/diagnostics/activity-model";
import { DetailsTab } from "@/components/diagnostics/details-tab";
import { EventList } from "@/components/diagnostics/event-list";
import { calmDetail, headlineFor, type PartHealth, partsHealth } from "@/components/diagnostics/health-model";
import { PartRow } from "@/components/diagnostics/part-row";
import { useDiagnosticsData } from "@/components/diagnostics/use-diagnostics-data";
import { Dot } from "@/components/new-look/dot";
import { Headline } from "@/components/new-look/headline";
import { NewLookPage, PageTitle, SectionHeading } from "@/components/new-look/new-look-page";
import { NothingMatches, Panel } from "@/components/new-look/panel";
import { Tabs } from "@/components/new-look/tabs";
import { Spinner } from "@/components/shared/spinner";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useManifests } from "@/hooks/use-manifests";
import { useQueryParams } from "@/hooks/use-query-params";
import { useAppStore } from "@/state/store";
import { DIAGNOSTICS_PATH } from "@/utils/app-routes";
import { clockTime, dayAtTime } from "@/utils/day-time";
import { MS_PER_SECOND } from "@/utils/format";
import { latestOutage, MISSED, outageText } from "@/utils/outage";
import { toggled } from "@/utils/toggle";

type DiagnosticsTab = "overview" | "details";

/** An address on this page that keeps a link's own time range, which a plain address would drop. */
function diagnosticsHref(query: Record<string, string>, windowParam: string | null): string {
  const params = new URLSearchParams(query);
  if (windowParam) params.set("window", windowParam);
  const search = params.toString();
  return search ? `${DIAGNOSTICS_PATH}?${search}` : DIAGNOSTICS_PATH;
}

/** "Hassette 0.60.0, running since today at 3:12 AM". */
function runningSince(version: string, startedAt: number, nowMs: number): string {
  return `Hassette ${version}, running since ${dayAtTime(startedAt, nowMs, clockTime(startedAt))}`;
}

export function DiagnosticsPage() {
  useDocumentTitle("Diagnostics");
  const data = useDiagnosticsData();
  const qp = useQueryParams();
  const tab: DiagnosticsTab = qp.get("tab") === "details" ? "details" : "overview";
  const windowParam = qp.get("window");
  // The same counts Details shows in amber.
  const lost = data.counters?.some((row) => row.count > 0);
  const tabs = [
    { id: "overview", label: "Overview", href: diagnosticsHref({}, windowParam) },
    {
      id: "details",
      label: "Details",
      href: diagnosticsHref({ tab: "details" }, windowParam),
      attention: lost ? "something was lost or failed" : null,
    },
  ] as const;
  const connection = useAppStore((s) => s.connection);
  const restartEpochSeconds = useAppStore((s) => s.restartEpochSeconds);
  // Re-renders as time passes, so "Today" turns into "Yesterday" on a page left open.
  useAppStore((s) => s.tick);
  const { data: manifests = [] } = useManifests();
  // Which parts are open. Undefined until one is picked, so the first one with a problem starts open.
  const [picked, setPicked] = useState<string[] | undefined>(undefined);

  if (data.loading) return <Spinner />;

  const nowMs = Date.now();
  const appNames = new Map(manifests.map((manifest) => [manifest.app_key, manifest.display_name]));
  const appName = (appKey: string) => appNames.get(appKey) ?? appKey;
  const { status, history, counters, range } = data;

  const startedAt =
    restartEpochSeconds ?? (status ? data.statusUpdatedAt / MS_PER_SECOND - status.uptime_seconds : null);
  const lostConnections = history?.outages ?? [];
  const missedSpell = history && latestOutage(history, nowMs);
  const healthInput = {
    services: data.services,
    homeAssistantConnected: status?.websocket_connected ?? null,
    starting: status?.status === "starting",
    appsReleased: status?.bootstrap_released ?? true,
    logPersistenceActive: status?.log_persistence_active ?? true,
    historyUnreadable: data.historyUnreadable,
    disconnectedSince: lostConnections.find((lost) => lost.ending === "still_down")?.started_ts ?? null,
    // A reconnect from before this run says nothing about how long this one has been connected.
    connectedSince:
      lostConnections.find((lost) => lost.ending === "reconnected" && (lost.ended_ts ?? 0) >= (startedAt ?? 0))
        ?.ended_ts ?? null,
    counters: counters ?? [],
    range,
  };
  const parts = partsHealth(healthInput);
  // A past outage doesn't hide that the database couldn't be read, which `topLine` says.
  const readable = !data.historyPending && !data.historyError && !data.countersError;
  const headline = headlineFor(
    {
      ...healthInput,
      connection,
      statusError: data.statusError,
      calm: history ? calmDetail(history, range, data.sinceRestart) : "",
      outage:
        readable && missedSpell ? { text: outageText(missedSpell, nowMs), missed: MISSED[missedSpell.what] } : null,
    },
    parts,
  );

  // Broken parts first, then ones that aren't ready, so the first of them opens.
  const unhealthy = parts
    .filter((part) => part.level !== "good")
    .sort((a, b) => Number(b.level === "bad") - Number(a.level === "bad"));
  const rest = parts.filter((part) => part.level === "good");
  const open = picked ?? unhealthy.slice(0, 1).map((part) => part.part);

  function topLine() {
    const own = <Headline tone={headline.tone} title={headline.title} detail={headline.detail || undefined} />;
    if (headline.tone !== "good") return own;
    // "Working normally" waits for the database's answer, so it never shows just before "can't read".
    if (data.historyPending) return <Headline tone="good" title="Checking Hassette…" />;
    // Without that answer there's no saying that all is well. Activity and Details say what went wrong.
    if (data.historyError || data.countersError) {
      const detail = "Every part is running, but what happened before couldn’t be loaded.";
      return <Headline tone="warn" title="Can’t check Hassette’s history." detail={detail} />;
    }
    return own;
  }

  const partRow = (health: PartHealth) => (
    <PartRow
      key={health.part}
      health={health}
      open={open.includes(health.part)}
      onToggle={() => setPicked(toggled(open, health.part))}
      detailsHref={
        counters?.some((row) => row.part === health.part)
          ? diagnosticsHref({ tab: "details", part: health.part }, windowParam)
          : null
      }
    />
  );

  function activity() {
    const partOf = (service: string) => data.services.find((entry) => entry.name === service)?.part;
    const entries = activityEntries({ history, counters: counters ?? [], partOf, appName });
    if (entries.length > 0) {
      return (
        <>
          <EventList entries={entries} nowMs={nowMs} />
          {data.historyError && <p className="text-[15px] text-[var(--look-ink-dim)]">{data.historyError}</p>}
        </>
      );
    }
    let nothing = history ? "No restarts or lost connections in this time range." : "Loading activity…";
    if (data.historyError) nothing = data.historyError;
    else if (data.historyUnreadable) nothing = "Activity can’t be read from the database.";
    return <NothingMatches>{nothing}</NothingMatches>;
  }

  return (
    <NewLookPage testId="diagnostics-page">
      <PageTitle title="Diagnostics" />
      {status && startedAt !== null && (
        <p className="m-0 flex items-center gap-2 text-[15px] text-[var(--look-ink-dim)]" data-testid="diag-version">
          {connection === "connected" && <Dot tone="good" />}
          {runningSince(status.version ?? "", startedAt, nowMs)}
        </p>
      )}
      <Tabs label="Diagnostics" tabs={tabs} active={tab} />
      <div role="tabpanel" id={`tabpanel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "details" ? (
          <DetailsTab
            rows={counters}
            history={history}
            range={range}
            error={data.countersError}
            freezesError={data.freezesError}
            appName={appName}
            focusPart={qp.get("part")}
            startedAt={data.sinceRestart ? startedAt : null}
            nowMs={nowMs}
          />
        ) : (
          <>
            {topLine()}
            {unhealthy.length > 0 && <Panel testId="diag-problems">{unhealthy.map(partRow)}</Panel>}
            <SectionHeading>Activity</SectionHeading>
            {activity()}
            <SectionHeading>{unhealthy.length > 0 ? "Everything else" : "Parts of Hassette"}</SectionHeading>
            {rest.length > 0 && <Panel testId="diag-parts">{rest.map(partRow)}</Panel>}
          </>
        )}
      </div>
    </NewLookPage>
  );
}
