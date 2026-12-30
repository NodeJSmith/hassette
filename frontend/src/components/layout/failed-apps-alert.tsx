import { useMemo } from "react";
import { useLocation, useSearch } from "wouter";

import type { AppManifest } from "@/api/endpoints";
import { useManifests } from "@/hooks/use-manifests";
import { type LiveAppStatus, useAppStore } from "@/state/store";
import { appLiveStatus, instanceLiveStatus } from "@/utils/app-data";
import { appKeyOfPath, parseInstanceParam } from "@/utils/app-routes";
import { DOWN_STATUSES, isFailureStatus } from "@/utils/status";

import { AlertBanner } from "./alert-banner";

interface FailedApp {
  app_key: string;
  error_message: string | null;
}

/** The App Detail page being read, if any: its app, and the instance picked on it. */
interface PageSubject {
  appKey: string | null;
  instanceName: string | undefined;
}

/**
 * Whether the page already says this app failed: it's that app's own page, showing every instance or one that's down.
 * With a healthy instance picked, the page says nothing about the others, so the banner still has to.
 */
function saidByPage(manifest: AppManifest, appStatuses: LiveAppStatus, page: PageSubject): boolean {
  if (manifest.app_key !== page.appKey) return false;
  const picked = manifest.instances?.find((instance) => instance.instance_name === page.instanceName);
  return !picked || DOWN_STATUSES.has(instanceLiveStatus(appStatuses, manifest, picked));
}

/** Single source of truth for which failed apps the banner lists — shared by the zustand
 * selector and the `useMemo` below so the two can never drift out of lockstep with each other
 * (a field added to `FailedApp` only has to be added here, not mirrored into a second hand-joined
 * key string). */
function computeFailedApps(manifests: AppManifest[], appStatuses: LiveAppStatus, page: PageSubject): FailedApp[] {
  return manifests
    .filter((m) => isFailureStatus(appLiveStatus(appStatuses, m)) && !saidByPage(m, appStatuses, page))
    .map((m) => ({
      app_key: m.app_key,
      error_message: m.error_message ?? null,
    }));
}

/**
 * Renders the alert banner when apps have failed.
 *
 * The shell mounts this above the routed `<Switch>` on every page but Apps, which leads with the
 * same apps and renders this itself only when its list fails to load, and Diagnostics, which is about Hassette
 * itself. An app's own page leaves that app out (`saidByPage`).
 *
 * `updateAppStatus` in `state/store.ts` spreads the ENTIRE `appStatus` record
 * into a brand-new object on every single `app_status_changed` WS message, for any app/instance —
 * so a naive `useAppStore((s) => s.appStatus)` selector would return a new reference (and force a
 * re-render + full manifest re-scan) on every unrelated status write anywhere in the system.
 *
 * The zustand selector below returns a stable primitive string instead — a
 * "selector must return a primitive" invariant, needed for referential equality to actually hold (a freshly-built object or array compares unequal on
 * every store write no matter its contents, which is also why zustand's `useShallow` doesn't help
 * here: its one-level shallow-equal check still sees fresh `{app_key, error_message}` objects as
 * different on every recompute). Zustand still re-invokes the selector on every `appStatus` write
 * — the filter+map+join is cheap — but only triggers a re-render when the resulting string
 * differs, i.e. when the actual set of failing apps (or their messages) changes.
 *
 * The real `{app_key, error_message}[]` array `AlertBanner` needs is then derived via `useMemo`
 * keyed on that string (plus `manifests`, since `error_message` and the manifest list itself can
 * change independent of `appStatus`), reading a one-time snapshot of `appStatus` via `getState()`
 * rather than subscribing to it a second time. Both the key and the array are built from
 * `computeFailedApps()` so there's only one place that decides which fields identify a "failed
 * app" — see its doc comment.
 */
export function FailedAppsAlert() {
  const { data: manifests = [] } = useManifests();
  const [location] = useLocation();
  const appKey = appKeyOfPath(location);
  const instanceName = parseInstanceParam(new URLSearchParams(useSearch()).get("instance"));

  const failedAppsKey = useAppStore((s) =>
    computeFailedApps(manifests, s.appStatus, { appKey, instanceName })
      .map((f) => `${f.app_key}:${f.error_message ?? ""}`)
      .join("|"),
  );

  const failedApps = useMemo(() => {
    const appStatuses = useAppStore.getState().appStatus;
    return computeFailedApps(manifests, appStatuses, { appKey, instanceName });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- appStatus is read via getState(), not subscribed; failedAppsKey drives recomputation
  }, [failedAppsKey, manifests, appKey, instanceName]);

  return <AlertBanner failedApps={failedApps} />;
}
