import { useQuery } from "@tanstack/react-query";
import { Link } from "wouter";

import { getSystemStatus } from "../../api/endpoints";
import { queryKeys } from "../../lib/query-keys";
import { useAppStore } from "../../state/store";
import { momentText } from "../../utils/day-time";
import { AlertShell } from "../shared/alert-shell";
import { IconWarning } from "../shared/icons";

/** Says that the server can't read its database, so a page may be missing history or showing an old copy. */
export function TelemetryDegradedBanner() {
  const telemetryDegraded = useAppStore((s) => s.telemetryDegraded);

  if (!telemetryDegraded) return null;

  return (
    <AlertShell
      tone="warning"
      className="mb-2 flex items-center gap-3 text-sm text-[var(--look-warn)]"
      role="alert"
      data-testid="telemetry-degraded-banner"
    >
      <IconWarning />
      <span className="flex-1 leading-[var(--text-body-leading)]">
        Hassette can&rsquo;t read its history, so some of this page may be missing or old.{" "}
        <Link href="/diagnostics">See Diagnostics</Link>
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
