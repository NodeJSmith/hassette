import { toast } from "sonner";

import { type AppManifest, type AppStatus, type ResourceStatus, setDebugCapture } from "@/api/endpoints";
import { Dropdown } from "@/components/new-look/dropdown";
import { PILL_CLASS } from "@/components/new-look/new-look-page";
import { ActionButtons } from "@/components/shared/action-buttons";
import { useAsyncAction } from "@/hooks/use-async-action";
import { cn } from "@/lib/utils";

/** The dropdown's value for "every instance". No instance can be named with an empty string. */
const ALL_INSTANCES = "";

interface HeaderProps {
  manifest: AppManifest;
  /** The picked instance; `undefined` for the whole app. */
  instanceName: string | undefined;
  onPickInstance: (name: string | undefined) => void;
  status: AppStatus | ResourceStatus | "unknown";
  /** "Running since today at 3:12:40 AM", or the state it's in. */
  statusText: string;
  /** Turns debug capture on or off and reloads the app's record. */
  onDebugChanged: () => Promise<void>;
}

function DebugButton({
  manifest,
  instanceName,
  onDebugChanged,
}: Omit<HeaderProps, "onPickInstance" | "status" | "statusText">) {
  const { loading, run } = useAsyncAction();
  const instances = (manifest.instances ?? []).filter(
    (instance) => instanceName === undefined || instance.instance_name === instanceName,
  );
  const capturing = instances.some((instance) => instance.debug_capture);
  return (
    <button
      type="button"
      className={cn(
        PILL_CLASS,
        "cursor-pointer border",
        capturing && "border-[var(--look-accent)] bg-[var(--look-accent-bg)] font-semibold text-[var(--look-accent)]",
      )}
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
      {capturing ? "Capturing debug logs" : "Capture debug logs"}
    </button>
  );
}

export function AppDetailHeader(props: HeaderProps) {
  const { manifest, instanceName, onPickInstance, status, statusText } = props;
  const instances = manifest.instances ?? [];
  const several = manifest.instance_count > 1;
  const current = instances.find((instance) => instance.instance_name === instanceName);
  const orphaned = several && current?.in_current_config === false;
  // A removed app has no config to start or reload from. An instance it still tracks can only be stopped.
  const removed = manifest.in_current_config === false;
  // A blocked app's instances read "stopped", and the server refuses to start them.
  const actionStatus = manifest.status === "blocked" ? "blocked" : status;

  return (
    <div className="flex flex-wrap items-start justify-between gap-x-5 gap-y-2.5">
      <div className="min-w-0">
        <h1 className="m-0 font-[family-name:var(--look-font)] text-lg font-semibold" data-testid="app-title">
          {manifest.display_name}
        </h1>
        <p className="m-0 flex items-center gap-2 text-sm text-[var(--look-ink-dim)]" data-testid="app-status">
          {status === "running" && (
            <span
              className="inline-block size-2.5 shrink-0 rounded-full bg-[var(--look-good-dot)]"
              aria-hidden="true"
            />
          )}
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
              ...instances.map((instance) => ({ value: instance.instance_name, text: instance.instance_name })),
            ]}
            value={instanceName ?? ALL_INSTANCES}
            defaultValue={ALL_INSTANCES}
            onChange={(value) => onPickInstance(value === ALL_INSTANCES ? undefined : value)}
            testId="instance-picker"
          />
        )}
        {(!removed || instanceName !== undefined) && (
          <ActionButtons
            appKey={manifest.app_key}
            status={actionStatus}
            confirmStop
            // A removed app has no app-wide Start or Reload, so what it still tracks can only be stopped.
            {...((several || removed) && current
              ? { instance: current.instance_name, instanceOrphaned: orphaned || removed }
              : {})}
          />
        )}
        {!removed && !orphaned && <DebugButton {...props} />}
      </div>
    </div>
  );
}
