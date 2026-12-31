import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useLocation } from "wouter";

import {
  type ExecutionDetail,
  getAppJobs,
  getAppListeners,
  getExecutionDetail,
  getLastRuns,
  getTimeline,
  type JobData,
  type ListenerData,
} from "@/api/endpoints";
import { CodeTab } from "@/components/app-detail/code-tab";
import { ConfigTab } from "@/components/app-detail/config-tab";
import { BackLink } from "@/components/layout/back-link";
import { LazyLogView } from "@/components/logs/lazy-log-view";
import { Headline } from "@/components/new-look/headline";
import { NewLookPage } from "@/components/new-look/new-look-page";
import { OutageStrip } from "@/components/new-look/outage-strip";
import { NothingMatches } from "@/components/new-look/panel";
import { SentenceText } from "@/components/new-look/run-text";
import { Tabs } from "@/components/new-look/tabs";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { Traceback } from "@/components/new-look/traceback";
import { UnreadEditsStrip } from "@/components/new-look/unread-edits-strip";
import { ErrorAlert } from "@/components/shared/error-alert";
import { Spinner } from "@/components/shared/spinner";
import { useCorrectUrl } from "@/hooks/use-correct-url";
import { useDocumentTitle } from "@/hooks/use-document-title";
import { useEntityNames } from "@/hooks/use-entity-names";
import { useManifest } from "@/hooks/use-manifest";
import { useQueryInvalidator } from "@/hooks/use-query-invalidator";
import { useQueryParams } from "@/hooks/use-query-params";
import { isExecutionDefined, useAppExecution } from "@/hooks/use-scoped-execution";
import { lastFetchFailed, useScopedQuery } from "@/hooks/use-scoped-query";
import { useTimeScope } from "@/hooks/use-time-scope";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { hasLosses, instanceLiveStatus } from "@/utils/app-data";
import { appDetailPath, type AppDetailTab, appsReturnPath, parseInstanceParam } from "@/utils/app-routes";
import { handlerLines, lineStatus } from "@/utils/handler-lines";
import { RANGE_TEXT } from "@/utils/time-window";

import { Activity, type ActivityFilters, isShow } from "./app-detail-activity";
import type { RunEntry } from "./app-detail-activity-model";
import { HandlerLines } from "./app-detail-handlers";
import { AppDetailHeader } from "./app-detail-header";
import { headlineFor, problemFrom } from "./app-detail-model";
import { isSettled } from "./app-detail-opened-rows";
import { appState, notWorkingOf, statusText, stoppedReason } from "./app-detail-status";

/** How Activity and the handler lines follow finished runs: once they pause, and at least this often. */
const REFRESH_DEBOUNCE_MS = 2000;
const REFRESH_MAX_WAIT_MS = 10_000;
/** How many status changes are read to find the latest start. */
const STARTS_LIMIT = 40;
const REFUSED_LIMIT = 50;
const REFUSED_RESYNC_MS = 30_000;

interface Props {
  params: {
    key: string;
    tab?: AppDetailTab;
    /** A handler or job a link named, as `listener/12` or `job/3`. */
    handler?: string;
    /** A run a link named, which arrives open. */
    execId?: string;
  };
}

interface Registrations {
  listeners: ListenerData[];
  jobs: JobData[];
}

/** The handler or job a `listener/12` or `job/3` link names. */
function registrationFor(ref: string, { listeners, jobs }: Registrations): ListenerData | JobData | undefined {
  const [kind, id] = ref.split("/");
  return kind === "job"
    ? jobs.find((job) => job.job_id === Number(id))
    : listeners.find((listener) => listener.listener_id === Number(id));
}

/** A run fetched on its own, as the timeline would have listed it. */
function runEntry(appKey: string, detail: ExecutionDetail, registrations: Registrations): RunEntry | null {
  const { execution } = detail;
  if (!execution) return null;
  const isJob = execution.kind === "job";
  const id = (isJob ? execution.job_id : execution.listener_id) ?? 0;
  const registration = registrationFor(`${isJob ? "job" : "listener"}/${id}`, registrations);
  const job = registration && "job_id" in registration ? registration : null;
  const instanceName = registration?.instance_name ?? "";
  return {
    type: "run",
    ts: execution.execution_start_ts,
    app_key: appKey,
    instance_name: instanceName,
    run: {
      execution,
      handler: {
        kind: execution.kind,
        id,
        name: job?.job_name ?? "",
        // A handler or job that has since been removed leaves only its row id.
        handler_method: registration?.handler_method ?? `${execution.kind}_${id}`,
        instance_name: instanceName,
      },
      trigger_type: job?.trigger_type ?? null,
      trigger_label: job?.trigger_label ?? null,
      trigger_detail: job?.trigger_detail ?? null,
      calls: detail.api_writes,
      // The record counts every call, including any the response was too long to list.
      call_count: execution.call_count,
    },
  };
}

/** Another app starts over, so nothing opened, loaded or shown for the last one carries over. */
export function AppDetailPage({ params }: Props) {
  return <AppDetail key={params.key} params={params} />;
}

function AppDetail({ params }: Props) {
  const appKey = params.key;
  const tab: AppDetailTab = params.tab ?? "activity";
  const [location, navigate] = useLocation();
  const queryParams = useQueryParams();
  const correctUrl = useCorrectUrl();
  const queryClient = useQueryClient();
  const scope = useTimeScope();
  const name = useEntityNames();
  // Re-renders as time passes, so "today" turns into "yesterday" on a page left open.
  useAppStore((s) => s.tick);

  const instanceParam = queryParams.get("instance");
  const instanceName = parseInstanceParam(instanceParam);

  const manifestQuery = useManifest(appKey);
  const manifest = manifestQuery.data;
  useDocumentTitle(manifest?.display_name ?? "App");

  const listeners = useScopedQuery(
    queryKeys.appListeners.base(appKey, instanceName),
    (since, signal) => getAppListeners(appKey, instanceName, since, signal),
    { placeholderData: keepPreviousData },
  );
  const jobs = useScopedQuery(
    queryKeys.appJobs.base(appKey, instanceName),
    (since, signal) => getAppJobs(appKey, instanceName, since, signal),
    { placeholderData: keepPreviousData },
  );
  const lastRuns = useScopedQuery(
    queryKeys.lastRuns.base(appKey, instanceName),
    (since, signal) => getLastRuns(appKey, instanceName, since, signal),
    { placeholderData: keepPreviousData },
  );
  const failed = useScopedQuery(
    queryKeys.timeline.base(appKey, instanceName, ["failed"]),
    (since, signal) =>
      getTimeline({ appKey, instanceName, since, include: ["run"], show: ["failed", "timed_out"], limit: 1 }, signal),
    { placeholderData: keepPreviousData },
  );
  const refused = useScopedQuery(
    queryKeys.timeline.base(appKey, instanceName, ["refused"]),
    (since, signal) =>
      getTimeline(
        { appKey, instanceName, since, include: ["run", "write"], show: ["refused"], limit: REFUSED_LIMIT },
        signal,
      ),
    // A call made outside any run is announced by nothing, so this asks again on its own.
    { placeholderData: keepPreviousData, refetchInterval: REFUSED_RESYNC_MS },
  );
  // Every status change on record, whatever the time range: the app may have started long before it.
  const changes = useQuery({
    queryKey: queryKeys.timeline.base(appKey, instanceName, ["changes"]),
    queryFn: ({ signal }) => getTimeline({ appKey, instanceName, include: ["app"], limit: STARTS_LIMIT }, signal),
  });
  const { execId } = params;
  const linked = useQuery({
    queryKey: queryKeys.executionDetail(execId ?? ""),
    queryFn: ({ signal }) => getExecutionDetail(execId as string, signal),
    enabled: execId !== undefined,
  });

  const execution = useAppExecution(appKey);
  const useRefreshOnRun = (queryKey: readonly unknown[]) =>
    useQueryInvalidator(execution, isExecutionDefined, queryKey, REFRESH_DEBOUNCE_MS, REFRESH_MAX_WAIT_MS);
  useRefreshOnRun(queryKeys.appListeners.prefix(appKey));
  useRefreshOnRun(queryKeys.appJobs.prefix(appKey));
  useRefreshOnRun(queryKeys.lastRuns.prefix(appKey));
  useRefreshOnRun(queryKeys.timeline.prefix(appKey));
  useRefreshOnRun(queryKeys.timelineCounts.prefix(appKey));

  const appsQuery = useAppStore((s) => s.appsQuery);
  const live = useAppStore((s) => s.appStatus);
  const state = manifest ? appState(manifest, instanceName, live) : null;
  // A start or stop adds a row to Activity, with no run to announce it.
  // Each instance's status, since one can stop while the app's own status stays the same.
  const instanceStatuses = state?.instances.map((i) => instanceLiveStatus(live, state.row, i)).join();
  useQueryInvalidator(instanceStatuses, (key) => key !== undefined, queryKeys.timeline.prefix(appKey));

  const registrations: Registrations = { listeners: listeners.data ?? [], jobs: jobs.data ?? [] };
  const lines = handlerLines(registrations.listeners, registrations.jobs);
  const loaded = manifest !== undefined && listeners.data !== undefined && jobs.data !== undefined;

  // A `?handler=` or a link to a handler picks its line; the link's form is rewritten once its name is known.
  const handlerParam = queryParams.get("handler");
  const linkedHandler = params.handler && !execId ? params.handler : null;
  useEffect(() => {
    if (!linkedHandler || !loaded) return;
    const method = registrationFor(linkedHandler, registrations)?.handler_method;
    const query = new URLSearchParams();
    if (instanceName !== undefined) query.set("instance", instanceName);
    if (method) query.set("handler", method);
    const suffix = query.size > 0 ? `?${query.toString()}` : "";
    correctUrl(`${appDetailPath(appKey)}${suffix}`);
  });

  // The Overview and Handlers tabs' old addresses.
  useEffect(() => {
    if (/\/(overview|handlers)$/.test(location))
      correctUrl(appDetailPath(appKey, "activity", { instance: instanceName }));
  }, [location, appKey, instanceName, correctUrl]);

  // A stale `?instance=` (a renamed or removed name) drops the param rather than picking another instance.
  useEffect(() => {
    if (!manifest || instanceParam === null) return;
    if (!manifest.instances?.some((i) => i.instance_name === instanceName)) {
      // Only the param goes, so a link's run and filters stay.
      queryParams.set({ instance: null });
    }
  });

  const [showTraceback, setShowTraceback] = useState(false);

  const error = manifestQuery.error ?? listeners.error ?? jobs.error;
  if (!manifest || !state || !loaded) return error ? <ErrorAlert>{error.message}</ErrorAlert> : <Spinner />;

  const nowMs = Date.now();
  const allInstances = manifest.instance_count > 1 && instanceName === undefined;
  const filters: ActivityFilters = {
    handler: handlerParam,
    show: (queryParams.get("show") ?? "").split(",").filter(isShow),
    search: queryParams.get("search") ?? "",
  };
  const setFilters = (next: Partial<ActivityFilters>) => {
    const merged = { ...filters, ...next };
    queryParams.set({ handler: merged.handler, show: merged.show.join(","), search: merged.search });
  };

  const statuses = lines.map((line) => ({ name: line.name, method: line.method, ...lineStatus(line) }));
  const latestRunner = statuses
    .flatMap((status) => (status.lastRun === null ? [] : [{ name: status.name, ts: status.lastRun }]))
    .sort((a, b) => b.ts - a.ts)[0];
  const notWorking = notWorkingOf(manifest, state, live);
  const problem = problemFrom(failed.data?.entries ?? [], refused.data?.entries ?? []);
  const lookupError = failed.error ?? refused.error;
  const checking = failed.data === undefined || refused.data === undefined;
  const range = RANGE_TEXT[scope.preset];
  const mayBeMissing = lastFetchFailed(failed) || hasLosses(failed.data?.losses);
  let headline = headlineFor(
    {
      notWorking,
      problem,
      runs: statuses.find(({ method }) => method === problem?.entry?.run.handler.handler_method) ?? null,
      lastRun: latestRunner ?? null,
      stopped: stoppedReason(manifest, state),
      range,
      removedBefore: failed.data?.removed_before ?? null,
      mayBeMissing,
    },
    name,
    nowMs,
  );
  // What loaded before a lookup broke still happened. "No failures" would no longer be known, and neither would "a
  // refused call" when it's the failures that never loaded.
  const headlineKnown = notWorking !== null || problem?.kind === "failed" || (problem !== null && !checking);
  if (lookupError && !headlineKnown) {
    headline = {
      tone: "warn",
      title: "Couldn't check for failures.",
      detail: [`Couldn't read the recorded runs: ${lookupError.message}`],
    };
  }

  // Without a known headline, the headline itself reports the lookup.
  const refreshError = error ?? (headlineKnown ? lookupError : null);

  const linkedRun = linked.data ? runEntry(appKey, linked.data, registrations) : null;
  const pinnedEntry = execId ? linkedRun : (problem?.entry ?? null);
  const pinned = pinnedEntry && { entry: pinnedEntry, byLink: execId !== undefined };
  // Which run is the newest problem isn't known until both lookups answer for this range.
  const pinnedSettled = execId !== undefined || [failed, refused].every(isSettled);
  const linkedGone = execId !== undefined && !linked.isPending && !linked.isError && !linkedRun;

  const tabs = [
    { id: "activity", label: "Activity", href: appDetailPath(appKey, "activity", { instance: instanceName }) },
    { id: "logs", label: "Logs", href: appDetailPath(appKey, "logs", { instance: instanceName }) },
    { id: "code", label: "Code", href: appDetailPath(appKey, "code", { instance: instanceName }) },
    { id: "config", label: "Config", href: appDetailPath(appKey, "config", { instance: instanceName }) },
  ] as const;
  const traceback = notWorking
    ? (state.down[0]?.error_traceback ?? manifest.error_traceback)
    : problem?.entry?.run.execution.error_traceback;

  return (
    <NewLookPage testId="app-detail-page">
      <BackLink href={appsReturnPath(appsQuery)}>Apps</BackLink>
      {/* What's below is what loaded before the request that failed. */}
      {refreshError && (
        <div className="mb-3">
          <ErrorAlert data-testid="app-refresh-error">Couldn’t refresh this page: {refreshError.message}</ErrorAlert>
        </div>
      )}
      <AppDetailHeader
        manifest={manifest}
        instanceName={instanceName}
        onPickInstance={(next) => navigate(appDetailPath(appKey, tab, { instance: next }))}
        state={state}
        statusText={statusText(manifest, state, changes.data?.entries ?? [], nowMs)}
        onDebugChanged={() => queryClient.invalidateQueries({ queryKey: queryKeys.manifest.base(appKey) })}
      />
      <UnreadEditsStrip />
      <Tabs label="App sections" tabs={tabs} active={tab} />
      <div role="tabpanel" id={`tabpanel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "activity" && (
          <>
            {checking && !lookupError && !notWorking ? (
              <Spinner />
            ) : (
              <Headline
                tone={headline.tone}
                title={headline.title}
                detail={
                  (headline.detail.length > 0 || headline.count) && (
                    <>
                      <SentenceText sentence={headline.detail} />
                      {headline.count && <span className="block">{headline.count}</span>}
                    </>
                  )
                }
                footer={
                  traceback && (
                    <>
                      <button
                        type="button"
                        className={TEXT_LINK_CLASS}
                        aria-expanded={showTraceback}
                        onClick={() => setShowTraceback(!showTraceback)}
                      >
                        {showTraceback ? "Hide traceback" : "Show traceback"}
                      </button>
                      {showTraceback && <Traceback text={traceback} className="mt-2 bg-[var(--look-panel)]" />}
                    </>
                  )
                }
              />
            )}
            <OutageStrip nowMs={nowMs} />
            {lines.length > 0 ? (
              <HandlerLines
                lines={lines}
                lastRuns={lastRuns.data}
                lastRunsFailed={lastRuns.isError}
                mayBeMissing={mayBeMissing}
                name={name}
                nowMs={nowMs}
                picked={filters.handler}
                onPick={(method) => setFilters({ handler: method })}
                allInstances={allInstances}
                filename={manifest.filename}
                onViewCode={(line) => navigate(appDetailPath(appKey, "code", { line, instance: instanceName }))}
              />
            ) : (
              <NothingMatches>No handlers or scheduled jobs</NothingMatches>
            )}
            {linked.isError && (
              <div className="mt-4">
                <ErrorAlert>Couldn't read the run this link names: {linked.error.message}</ErrorAlert>
              </div>
            )}
            {linkedGone && (
              <p className="mt-4 mb-0 text-[var(--look-ink-dim)]" data-testid="run-gone">
                The run this link names is no longer recorded.
              </p>
            )}
            <Activity
              // A new link starts over, so its run is the open one.
              key={`${instanceName ?? ""} ${execId ?? ""}`}
              appKey={appKey}
              instanceName={instanceName}
              lines={lines}
              name={name}
              nowMs={nowMs}
              filters={filters}
              onFilter={setFilters}
              pinned={pinned}
              pinnedSettled={pinnedSettled}
              allInstances={allInstances}
            />
          </>
        )}
        {tab === "logs" && (
          <div className="mt-4">
            <LazyLogView appKey={appKey} instanceName={instanceName} />
          </div>
        )}
        {tab === "code" && <CodeTab appKey={appKey} lines={lines} />}
        {tab === "config" && (
          <div className="mt-4">
            <ConfigTab appKey={appKey} instanceName={instanceName} />
          </div>
        )}
      </div>
    </NewLookPage>
  );
}
