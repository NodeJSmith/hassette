import { toast } from "sonner";

import { type AppManifest, setDebugCapture } from "@/api/endpoints";
import { Dot } from "@/components/new-look/dot";
import { Dropdown } from "@/components/new-look/dropdown";
import { PILL_CLASS } from "@/components/new-look/new-look-page";
import { ActionButtons } from "@/components/shared/action-buttons";
import { Button } from "@/components/ui/button";
import { useAsyncAction } from "@/hooks/use-async-action";
import { cn } from "@/lib/utils";
import { nameList } from "@/utils/format";
import { planActions, shortState } from "@/utils/instances";

import type { AppState } from "./app-detail-status";

/** The dropdown's value for "every instance". No instance can be named with an empty string. */
const ALL_INSTANCES = "";
const CAPTURING_CLASS =
  "border-[var(--look-accent)] bg-[var(--look-accent-bg)] font-semibold text-[var(--look-accent)] dark:border-[var(--look-accent)] dark:bg-[var(--look-accent-bg)]";

interface HeaderProps {
  manifest: AppManifest;
  /** The picked instance; `undefined` for the whole app. */
  instanceName: string | undefined;
  onPickInstance: (name: string | undefined) => void;
  state: AppState;
  /** "Running since today at 3:12 AM", "2 of 3 running. kitchen is stopped.", or the state it's in. */
  statusText: string;
  /** Turns debug capture on or off and reloads the app's record. */
  onDebugChanged: () => Promise<void>;
}

/**
 * Debug capture for what the page shows. With every instance shown and only some capturing, a press turns it on for
 * the rest: turning one off is done with that instance picked, or once all are on.
 */
function DebugButton({ manifest, instanceName, onDebugChanged }: HeaderProps) {
  const { loading, run } = useAsyncAction();
  const configured = (manifest.instances ?? []).filter((instance) => instance.in_current_config !== false);
  const shown = configured.filter((instance) => instanceName === undefined || instance.instance_name === instanceName);
  const on = shown.filter((instance) => instance.debug_capture).map((instance) => instance.instance_name);
  const capturing = shown.length > 0 && on.length === shown.length;
  const all = instanceName === undefined && configured.length > 1 ? " for all" : "";
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className={cn(PILL_CLASS, capturing && CAPTURING_CLASS)}
        aria-pressed={capturing}
        disabled={loading}
        data-testid="btn-debug-capture"
        onClick={() =>
          void run(async () => {
            try {
              await setDebugCapture(manifest.app_key, instanceName, !capturing);
            } catch (err) {
              toast.error(`Couldn't change debug logging: ${err instanceof Error ? err.message : String(err)}`);
              throw err;
            }
            await onDebugChanged();
          })
        }
      >
        {capturing ? `Capturing debug logs${all}` : `Capture debug logs${all}`}
      </Button>
      {!capturing && on.length > 0 && (
        // On its own line under the row of controls, without making the row wider.
        <span
          className="-ms-2 w-0 min-w-full text-end text-sm text-[var(--look-ink-dim)] max-mobile:text-start"
          data-testid="debug-partial"
        >
          Already on for {nameList(on)}.
        </span>
      )}
    </>
  );
}

export function AppDetailHeader(props: HeaderProps) {
  const { manifest, instanceName, onPickInstance, state, statusText } = props;
  const several = manifest.instance_count > 1;
  // A removed app has no config to start or reload from. An instance it still tracks can only be stopped.
  const removed = manifest.in_current_config === false;
  const orphaned = several && state.all.some((i) => i.name === instanceName && !i.inConfig);
  const actions = planActions({
    appKey: manifest.app_key,
    instances: state.all,
    picked: instanceName,
    status: state.status,
    several,
    blocked: state.status === "blocked",
    removed,
  });
  const allRunning =
    several && instanceName === undefined
      ? state.all.every((instance) => shortState(instance) === null)
      : state.status === "running";

  return (
    <div className="flex flex-wrap items-start justify-between gap-x-5 gap-y-2.5">
      <div className="min-w-0">
        {/* A heading, unlike other pages' names: the Code tab has no headline to be one. */}
        <h1 className="m-0 font-[family-name:var(--look-font)] text-lg font-semibold" data-testid="app-title">
          {manifest.display_name}
        </h1>
        <p className="m-0 flex items-center gap-2 text-sm text-[var(--look-ink-dim)]" data-testid="app-status">
          {allRunning && <Dot tone="good" />}
          <span>{statusText}</span>
        </p>
        {manifest.description && (
          <p className="m-0 max-w-[70ch] text-sm text-[var(--look-ink-dim)]" data-testid="app-description">
            {manifest.description}
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {several && (
          <Dropdown
            label="Instance"
            options={[
              { value: ALL_INSTANCES, text: "All" },
              ...state.all.map((instance) => {
                const short = shortState(instance);
                return { value: instance.name, text: short ? `${instance.name} (${short})` : instance.name };
              }),
            ]}
            value={instanceName ?? ALL_INSTANCES}
            defaultValue={ALL_INSTANCES}
            onChange={(value) => onPickInstance(value === ALL_INSTANCES ? undefined : value)}
            testId="instance-picker"
          />
        )}
        {/* Another app or instance starts with its own buttons, whatever is still running for the last one. */}
        <ActionButtons key={`${manifest.app_key} ${instanceName ?? ""}`} appKey={manifest.app_key} actions={actions} />
        {!removed && !orphaned && <DebugButton {...props} />}
      </div>
    </div>
  );
}
