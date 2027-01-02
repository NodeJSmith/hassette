import { toast } from "sonner";

import {
  type AppManifest,
  type AppStatus,
  type CalledTarget,
  type JobData,
  type ListenerData,
  type ResourceStatus,
} from "@/api/endpoints";
import type { LiveAppStatus } from "@/state/store";
import { appLiveStatus, instanceLiveStatus } from "@/utils/app-data";
import { appDetailPath, type HandlerKind, handlerPath, NAV_PAGES, targetCallsPath } from "@/utils/app-routes";
import { DOCS_URL, RELOAD_ALL_CONFIRM } from "@/utils/constants";
import { lastDotSegment, pluralize } from "@/utils/format";
import { reloadAllWithToast, reloadChangedWithToast } from "@/utils/reload";
import { STATUS_WORDS } from "@/utils/status";

export interface JumpItem {
  id: string;
  label: string;
  /** Set when the label is a name from code. */
  code?: boolean;
  /** What it is, at the far end of the row. */
  what?: string;
  /** Asked before `run`. */
  confirm?: { title: string; body: string; label: string };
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
  /** The targets matching `query`, as the server found them. */
  targets: CalledTarget[];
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
function statusNote(status: AppStatus | ResourceStatus): string | undefined {
  return status === "running" ? undefined : STATUS_WORDS[status];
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

function targetItems({ targets, range, navigate }: JumpSources): JumpItem[] {
  return targets.map((target) => {
    const label = target.name ?? target.id;
    const calls = `${pluralize(target.call_count, "call")} ${range}`;
    return {
      id: `target-${target.kind}-${target.id}`,
      label,
      what: target.kind === "entity" ? calls : `${target.kind}, ${calls}`,
      run: () => navigate(targetCallsPath(target)),
    };
  });
}

function pageItems({ navigate }: JumpSources): JumpItem[] {
  return NAV_PAGES.map((page) => ({ id: `page-${page.label}`, label: page.label, run: () => navigate(page.path) }));
}

/** Says a reload is running until it ends. "Jump to" has closed by then, and no button on the page shows it. */
function reloadFromJump(reload: () => Promise<void>): void {
  const waiting = toast.loading("Reloading…");
  void reload().finally(() => toast.dismiss(waiting));
}

function actionItems(): JumpItem[] {
  return [
    { id: "action-reload-changed", label: "Reload changed apps", run: () => reloadFromJump(reloadChangedWithToast) },
    {
      id: "action-reload-all",
      label: "Reload all apps",
      confirm: RELOAD_ALL_CONFIRM,
      run: () => reloadFromJump(reloadAllWithToast),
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
  const actions = actionItems();

  const groups: JumpGroup[] = query
    ? [
        { heading: "Apps", items: appItems(sources, matches) },
        { heading: "Handlers and jobs", items: handlerItems(sources, matches) },
        { heading: "Entities your apps called", items: targetItems(sources) },
        { heading: "Pages", items: pages.filter((item) => matches(item.label)) },
        { heading: "Actions", items: actions.filter((item) => matches(item.label)) },
      ]
    : [
        { heading: "Pages", items: pages },
        { heading: "Actions", items: actions },
      ];

  return groups.filter((group) => group.items.length > 0);
}
