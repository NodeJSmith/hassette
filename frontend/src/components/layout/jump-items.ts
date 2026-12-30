import { type AppManifest, type CalledDevice, type JobData, type ListenerData, stopApp } from "@/api/endpoints";
import type { LiveAppStatus } from "@/state/store";
import { appLiveStatus, instanceLiveStatus } from "@/utils/app-data";
import { appDetailPath, handlerPath, NAV_PAGES } from "@/utils/app-routes";
import { DOCS_URL } from "@/utils/constants";
import { lastDotSegment, pluralize } from "@/utils/format";
import { reloadAllWithToast, reloadChangedWithToast } from "@/utils/reload";
import { isFailureStatus } from "@/utils/status";

export interface JumpItem {
  id: string;
  label: string;
  /** Set when the label is a name from code. */
  code?: boolean;
  /** What it is, at the far end of the row. */
  what?: string;
  run: () => void;
}

export interface JumpGroup {
  heading: string;
  items: JumpItem[];
}

export interface JumpSources {
  query: string;
  manifests: AppManifest[];
  appStatuses: LiveAppStatus;
  listeners: ListenerData[];
  jobs: JobData[];
  /** The devices matching `query`, as the server found them. */
  devices: CalledDevice[];
  /** What the call counts cover, e.g. "in the last 24 hours". */
  range: string;
  navigate: (path: string) => void;
}

/** App names by key. Two apps can share a display name, and then the key is what tells them apart. */
function appNames(manifests: AppManifest[]): Map<string, string> {
  const counts = new Map<string, number>();
  for (const m of manifests) counts.set(m.display_name, (counts.get(m.display_name) ?? 0) + 1);
  return new Map(manifests.map((m) => [m.app_key, (counts.get(m.display_name) ?? 0) > 1 ? m.app_key : m.display_name]));
}

/** A status worth naming beside an app. A running one says nothing. */
function statusNote(status: string): string | undefined {
  return status === "running" ? undefined : `${status.charAt(0).toUpperCase()}${status.slice(1)}`;
}

function appItems({ manifests, appStatuses, navigate }: JumpSources, matches: (text: string) => boolean): JumpItem[] {
  const names = appNames(manifests);
  const items: JumpItem[] = [];
  for (const m of [...manifests].sort((a, b) => a.app_key.localeCompare(b.app_key))) {
    const label = names.get(m.app_key) ?? m.app_key;
    if (matches(`${label} ${m.app_key}`)) {
      items.push({
        id: `app-${m.app_key}`,
        label,
        what: statusNote(appLiveStatus(appStatuses, m)),
        run: () => navigate(appDetailPath(m.app_key)),
      });
    }
    if (m.instance_count <= 1) continue;
    for (const instance of m.instances ?? []) {
      if (!matches(instance.instance_name)) continue;
      const status = statusNote(instanceLiveStatus(appStatuses, m, instance));
      items.push({
        id: `instance-${m.app_key}-${instance.instance_name}`,
        label: instance.instance_name,
        what: [`Instance of ${label}`, status].filter(Boolean).join(", "),
        run: () => navigate(appDetailPath(m.app_key, undefined, { instance: instance.instance_name })),
      });
    }
  }
  return items;
}

function handlerItems(sources: JumpSources, matches: (text: string) => boolean): JumpItem[] {
  const { manifests, listeners, jobs, navigate } = sources;
  const names = appNames(manifests);
  // A removed app's registrations can outlive it in the history; only offer what can still be opened.
  const inApp = (kind: string, appKey: string) => `${kind} in ${names.get(appKey) ?? appKey}`;

  return [
    ...listeners
      .filter((l) => names.has(l.app_key))
      .map((l) => ({ listener: l, name: lastDotSegment(l.handler_method) }))
      .filter(({ name }) => matches(name))
      .map(({ listener, name }) => ({
        id: `handler-${listener.listener_id}`,
        label: name,
        code: true,
        what: inApp("Handler", listener.app_key),
        run: () => navigate(handlerPath(listener.app_key, "listener", listener.listener_id)),
      })),
    ...jobs
      .filter((j) => names.has(j.app_key) && matches(j.job_name))
      .map((job) => ({
        id: `job-${job.job_id}`,
        label: job.job_name,
        code: true,
        what: inApp("Scheduled job", job.app_key),
        run: () => navigate(handlerPath(job.app_key, "job", job.job_id)),
      })),
  ];
}

function deviceItems({ devices, range, navigate }: JumpSources): JumpItem[] {
  return devices.map((device) => {
    const label = device.name ?? device.id;
    const calls = `${pluralize(device.call_count, "call")} ${range}`;
    return {
      id: `device-${device.kind}-${device.id}`,
      label,
      what: device.kind === "entity" ? calls : `${device.kind}, ${calls}`,
      // Apps lists the calls to whatever its search names.
      run: () => navigate(`/apps?search=${encodeURIComponent(label)}`),
    };
  });
}

function pageItems({ navigate }: JumpSources): JumpItem[] {
  return NAV_PAGES.map((page) => ({ id: `page-${page.label}`, label: page.label, run: () => navigate(page.path) }));
}

function actionItems({ manifests, appStatuses }: JumpSources): JumpItem[] {
  return [
    { id: "action-reload-changed", label: "Reload changed apps", run: () => void reloadChangedWithToast() },
    { id: "action-reload-all", label: "Reload all apps", run: () => void reloadAllWithToast() },
    {
      id: "action-stop-failing",
      label: "Stop all failing apps",
      run: () => {
        // Live status, not m.status — see appLiveStatus for why the cached manifest can be stale.
        const failing = manifests.filter((m) => isFailureStatus(appLiveStatus(appStatuses, m)));
        void Promise.allSettled(failing.map((m) => stopApp(m.app_key)));
      },
    },
    { id: "action-open-docs", label: "Open the docs", run: () => window.open(DOCS_URL, "_blank", "noreferrer") },
  ];
}

/**
 * What "Jump to" lists, in order. Before anything is typed that's the pages and actions only.
 *
 * The app list carries an app outside config (`in_current_config: false`) only while one of its instances is flagged
 * needs-restart. The backend admits only stop for it, so it's left out of everything here.
 */
export function jumpGroups(input: JumpSources): JumpGroup[] {
  const sources = { ...input, manifests: input.manifests.filter((m) => m.in_current_config) };
  const query = sources.query.trim().toLowerCase();
  const matches = (text: string) => text.toLowerCase().includes(query);
  const pages = pageItems(sources);
  const actions = actionItems(sources);

  const groups: JumpGroup[] = query
    ? [
        { heading: "Apps", items: appItems(sources, matches) },
        { heading: "Handlers and jobs", items: handlerItems(sources, matches) },
        { heading: "Devices your apps called", items: deviceItems(sources) },
        { heading: "Pages", items: pages.filter((item) => matches(item.label)) },
        { heading: "Actions", items: actions.filter((item) => matches(item.label)) },
      ]
    : [
        { heading: "Pages", items: pages },
        { heading: "Actions", items: actions },
      ];

  return groups.filter((group) => group.items.length > 0);
}
