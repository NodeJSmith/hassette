import { useQuery } from "@tanstack/react-query";
import { Link } from "wouter";

import { Dot, type DotTone } from "@/components/new-look/dot";
import { cn } from "@/lib/utils";

import { getSystemStatus, WS_PATH } from "../../api/endpoints";
import { redactIngressToken, resolveWsUrl } from "../../lib/base-path";
import { queryKeys } from "../../lib/query-keys";
import type { ConnectionStatus } from "../../state/store";
import { useAppStore } from "../../state/store";
import { pluralize } from "../../utils/format";

type LinkTone = "live" | "bad" | "idle";

/** A live link also has a halo. */
const LINK_DOTS: Record<LinkTone, { tone: DotTone; className?: string }> = {
  live: { tone: "good", className: "bg-[var(--look-live-dot)] shadow-[0_0_0_3px_var(--look-live-halo)]" },
  bad: { tone: "bad" },
  idle: { tone: "idle" },
};

/** What the browser's own link to Hassette reads as while it isn't up. */
const BROWSER_STATUS: Record<Exclude<ConnectionStatus, "connected">, { tone: LinkTone; label: string }> = {
  connecting: { tone: "idle", label: "Connecting..." },
  reconnecting: { tone: "bad", label: "Reconnecting to Hassette..." },
  disconnected: { tone: "bad", label: "Not connected to Hassette" },
  unreachable: { tone: "bad", label: "Can't reach Hassette" },
};

/** `homeAssistant` is undefined until the server has said, which reads as connected. */
function connectionLine(connection: ConnectionStatus, homeAssistant: boolean | undefined) {
  if (connection !== "connected") return BROWSER_STATUS[connection];
  if (homeAssistant === false) return { tone: "bad", label: "No Home Assistant" } as const;
  return { tone: "live", label: "Connected" } as const;
}

/**
 * The one connection line. It tells two links apart: the browser's to Hassette, and Hassette's to Home Assistant,
 * which can only be known while the first one is up. Only a dot while both are up. Picking it opens Diagnostics.
 *
 * Render it once: it's a `role="status"` live region, and two would announce each change twice.
 */
export function ConnectionIndicator({ className }: { className?: string }) {
  const connection = useAppStore((s) => s.connection);
  // Refetched on the server's connectivity events and after every reconnect (use-websocket.ts).
  const { data } = useQuery({
    queryKey: queryKeys.systemStatus(),
    queryFn: ({ signal }) => getSystemStatus(signal),
  });

  const { tone, label } = connectionLine(connection, data?.websocket_connected);

  // The URL that keeps failing is the useful clue when it's misresolved (e.g. a wrong base path).
  // The ingress token is masked so a shared screenshot or copied URL doesn't carry it.
  const unreachableUrl = connection === "unreachable" ? redactIngressToken(resolveWsUrl(WS_PATH)) : null;

  return (
    <div
      className={cn("min-w-0", className)}
      role="status"
      data-testid="ws-indicator"
      title={unreachableUrl ? `Can't reach ${unreachableUrl}` : label}
    >
      <Link
        href="/diagnostics"
        className="flex min-h-9 items-center gap-2 rounded-md px-2 py-1.5 text-sm text-[var(--look-ink-dim)] no-underline hover:bg-[var(--look-hover)] hover:no-underline max-sidebar:min-h-[var(--size-touch)]"
      >
        <Dot {...LINK_DOTS[tone]} />
        <span className={tone === "live" ? "sr-only" : "min-w-0"} data-testid="health-label">
          {label}
        </span>
      </Link>
      {unreachableUrl && (
        // On a phone's header there's only room for the label, and the title has the URL.
        <span
          className="block px-2 text-xs break-all text-[var(--look-ink-dim)] max-sidebar:sr-only"
          data-testid="ws-url"
        >
          {unreachableUrl}
        </span>
      )}
    </div>
  );
}

function Indicator({ label, title, testId }: { label: string; title?: string; testId: string }) {
  return (
    <span className="flex min-w-0 items-center gap-2 px-2 text-xs" title={title} data-testid={testId}>
      <Dot tone="warn" className="size-2" />
      <span data-testid="health-label">{label}</span>
    </span>
  );
}

/** Hassette's own trouble counts. Renders nothing while there's none. */
export function TelemetryIndicators() {
  const connection = useAppStore((s) => s.connection);
  const telemetryDegraded = useAppStore((s) => s.telemetryDegraded);
  const droppedOverflow = useAppStore((s) => s.droppedOverflow);
  const droppedExhausted = useAppStore((s) => s.droppedExhausted);
  const droppedShutdown = useAppStore((s) => s.droppedShutdown);
  const errorHandlerFailures = useAppStore((s) => s.errorHandlerFailures);

  const droppedTotal = droppedOverflow + droppedExhausted + droppedShutdown;
  // A lost connection takes precedence: these counts are only as fresh as the last poll.
  const showDegraded = telemetryDegraded && connection === "connected";

  return (
    <div className="flex flex-col gap-1.5" aria-live="polite">
      {showDegraded && <Indicator label="database degraded" testId="degraded-indicator" />}
      {droppedTotal > 0 && (
        <Indicator
          label={`${droppedTotal} dropped`}
          title={`buffer full: ${droppedOverflow}, write failed: ${droppedExhausted}, during shutdown: ${droppedShutdown}`}
          testId="dropped-events-indicator"
        />
      )}
      {errorHandlerFailures > 0 && (
        <Indicator
          label={pluralize(errorHandlerFailures, "handler error")}
          title={`${pluralize(errorHandlerFailures, "user error handler invocation")} raised or timed out`}
          testId="error-handler-failures-indicator"
        />
      )}
    </div>
  );
}
