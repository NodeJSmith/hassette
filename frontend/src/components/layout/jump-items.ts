import { toast } from "sonner";

import { type AppManifest, type CalledDevice, type JobData, type ListenerData, stopApp } from "@/api/endpoints";
import type { LiveAppStatus } from "@/state/store";
import { appLiveStatus, instanceLiveStatus } from "@/utils/app-data";
import { appDetailPath, type HandlerKind, handlerPath, NAV_PAGES } from "@/utils/app-routes";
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
    // The label is the key when two apps share a display name, which still has to find them.
    if (matches(`${label} ${m.app_key} ${m.display_name}`)) {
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

/** A handler or job as it's listed, before rows that would read the same are told apart. */
interface Registration {
  item: JumpItem;
  /** What a handler listens to, or a job's schedule. */
  trigger: string;
}

function handlerItems(sources: JumpSources, matches: (text: string) => boolean): JumpItem[] {
  const { manifests, listeners, jobs, navigate } = sources;
  const names = appNames(manifests);
  const multiInstance = new Set(manifests.filter((m) => m.instance_count > 1).map((m) => m.app_key));

  function registration(
    id: string,
    name: string,
    kind: HandlerKind,
    handlerId: number,
    { app_key, instance_name }: { app_key: string; instance_name: string },
    trigger: string,
  ): Registration {
    // App Detail shows handlers one instance at a time, so a multi-instance app needs to be told which.
    const instance = multiInstance.has(app_key) ? instance_name : undefined;
    const app = names.get(app_key) ?? app_key;
    const type = kind === "listener" ? "Handler" : "Scheduled job";
    const item = {
      id,
      label: name,
      code: true,
      what: `${type} in ${instance ? `${app} (${instance})` : app}`,
      run: () => navigate(handlerPath(app_key, kind, handlerId, { instance })),
    };
    return { item, trigger };
  }

  // The history keeps the registrations of an app that has since left the config, which can't be opened.
  const found = [
    ...listeners
      .filter((l) => names.has(l.app_key))
      .map((l) =>
        registration(
          `handler-${l.listener_id}`,
          lastDotSegment(l.handler_method),
          "listener",
          l.listener_id,
          l,
          l.topic,
        ),
      ),
    ...jobs
      .filter((j) => names.has(j.app_key))
      .map((j) => registration(`job-${j.job_id}`, j.job_name, "job", j.job_id, j, j.trigger_label)),
  ].filter(({ item }) => matches(item.label));

  const rowText = ({ label, what }: JumpItem) => `${label}|${what}`;
  const counts = new Map<string, number>();
  for (const { item } of found) counts.set(rowText(item), (counts.get(rowText(item)) ?? 0) + 1);

  return found.map(({ item, trigger }) =>
    (counts.get(rowText(item)) ?? 0) > 1 ? { ...item, what: `${item.what}, ${trigger}` } : item,
  );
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

/** Stops each app, and says which ones didn't stop. */
async function stopWithToast(appKeys: string[]): Promise<void> {
  const results = await Promise.allSettled(appKeys.map((key) => stopApp(key)));
  const stuck = appKeys.filter((_, i) => results[i].status === "rejected");
  if (stuck.length > 0) toast.error(`Couldn't stop ${stuck.join(", ")}`);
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
        void stopWithToast(failing.map((m) => m.app_key));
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
