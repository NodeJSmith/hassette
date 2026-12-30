import { useQuery } from "@tanstack/react-query";

import { getSystemStatus } from "../../api/endpoints";
import { queryKeys } from "../../lib/query-keys";
import { useAppStore } from "../../state/store";
import { momentText } from "../../utils/day-time";
import { AlertShell } from "../shared/alert-shell";
import { IconWarning } from "../shared/icons";

/** Warns when telemetry is degraded — queue overflow, backpressure, or an unreachable database. */
export function TelemetryDegradedBanner() {
  const telemetryDegraded = useAppStore((s) => s.telemetryDegraded);
  const droppedOverflow = useAppStore((s) => s.droppedOverflow);
  const droppedExhausted = useAppStore((s) => s.droppedExhausted);

  if (!telemetryDegraded) return null;

  const totalDropped = droppedOverflow + droppedExhausted;

  return (
    <AlertShell
      tone="warning"
      className="mb-2 flex items-center gap-3 text-sm text-[var(--look-warn)]"
      role="alert"
      data-testid="telemetry-degraded-banner"
    >
      <IconWarning />
      <span className="flex-1 leading-[var(--text-body-leading)]">
        Telemetry is degraded
        {totalDropped > 0 ? ` — ${totalDropped} events dropped` : ""}. Some data may be missing.
      </span>
    </AlertShell>
  );
}

/** Says that the last config reload was rejected, so what's running no longer matches the files on disk. */
export function ConfigRejectedBanner() {
  const { data } = useQuery({
    queryKey: queryKeys.systemStatus(),
    queryFn: ({ signal }) => getSystemStatus(signal),
  });
  useAppStore((s) => s.tick); // so "today" turns into "yesterday" on a page left open
  const error = data?.config_reload_error;

  if (!error) return null;

  return (
    <AlertShell tone="danger" className="mb-2 text-sm" role="alert" data-testid="config-rejected-banner">
      <strong>Your last config edit isn&rsquo;t being used.</strong> Hassette rejected it{" "}
      {momentText(error.rejected_at, Date.now())} and kept the settings it had before. A restart could fail until this
      is fixed.
      <p className="mt-1 break-words">{error.message}</p>
      {error.file && (
        <p className="mt-1 break-all text-[var(--look-ink-detail)]">
          {error.file}
          {error.file_saved_at !== null &&
            error.file_saved_at !== undefined &&
            `, saved ${momentText(error.file_saved_at, Date.now())}`}
        </p>
      )}
    </AlertShell>
  );
}
