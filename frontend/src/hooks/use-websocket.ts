import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useLocation } from "wouter";

import { handleUnauthorized } from "../api/client";
import { getSystemStatus, WS_PATH } from "../api/endpoints";
import type { WsServerMessage } from "../api/ws-types";
import { validateWsMessage, WsValidationError } from "../api/ws-validator";
import { resolveWsUrl } from "../lib/base-path";
import { queryKeys } from "../lib/query-keys";
import { type ConnectionStatus, useAppStore } from "../state/store";

export const MAX_BACKOFF_MS = 30_000;
export const INITIAL_BACKOFF_MS = 1_000;
const BACKOFF_MULTIPLIER = 1.5;
export const HANDSHAKE_TIMEOUT_MS = 10_000;
export const AUTH_CHECK_TIMEOUT_MS = 5_000;
/** Consecutive never-opened attempts before the indicator switches to `unreachable`. */
export const UNREACHABLE_ATTEMPT_THRESHOLD = 5;
/** Each reconnect waits a random delay in `[base * (1 - JITTER_RATIO), base]`, so tabs that lost
 * the same server don't all reconnect in lockstep. Jitter only shortens the delay, never extends it. */
export const JITTER_RATIO = 0.5;
const DEFAULT_LOG_LEVEL = "INFO";

/** `base` shortened by a random fraction of up to `JITTER_RATIO`. `random` returns a value in `[0, 1)`. */
export function jitteredDelay(base: number, random: () => number = Math.random): number {
  return base * (1 - JITTER_RATIO * random());
}

function buildSubscribePayload(level: string): string {
  return JSON.stringify({
    type: "subscribe",
    data: { logs: true, min_log_level: level },
  });
}

export function useWebSocket(): void {
  const queryClient = useQueryClient();
  const [, navigate] = useLocation();
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  const wsRef = useRef<WebSocket | null>(null);
  const backoffRef = useRef(INITIAL_BACKOFF_MS);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hasConnectedRef = useRef(false);
  // Transport-level counterpart of hasConnectedRef: once any attempt reached onopen, the URL is
  // known to resolve, so later failures are a restart rather than an unreachable server.
  const hasOpenedRef = useRef(false);
  const neverOpenedAttemptsRef = useRef(0);

  useEffect(() => {
    let unmounted = false;
    let currentLogLevel = DEFAULT_LOG_LEVEL;

    function connect() {
      if (unmounted) return;

      // When retrying after a first-connection failure, show "Connecting..." instead of "Disconnected".
      // "unreachable" is left alone, so a retry doesn't flash back to "Connecting...".
      if (!hasConnectedRef.current && useAppStore.getState().connection === "disconnected") {
        useAppStore.getState().setConnection("connecting");
      }

      const socket = new WebSocket(resolveWsUrl(WS_PATH));
      wsRef.current = socket;

      // Tracks whether onopen has fired for THIS connection attempt (reset on every connect()
      // call via this closure). A close that arrives before onopen ever fired is this backend's
      // observable signal for a rejected handshake (auth failure) — see onclose below. This is
      // deliberately not `hasConnectedRef`, which tracks the app-level "connected" message across
      // the whole hook lifetime, not per-attempt transport-level open.
      let openedThisAttempt = false;

      let handshakeTimer: ReturnType<typeof setTimeout> | null = null;

      socket.onopen = () => {
        openedThisAttempt = true;
        hasOpenedRef.current = true;
        // The URL resolves after all, so "Can't reach server" is wrong while the handshake finishes.
        if (useAppStore.getState().connection === "unreachable") {
          useAppStore.getState().setConnection("connecting");
        }
        handshakeTimer = setTimeout(() => {
          if (!hasConnectedRef.current || useAppStore.getState().connection !== "connected") {
            socket.close();
          }
        }, HANDSHAKE_TIMEOUT_MS);
      };

      socket.onmessage = (e: MessageEvent) => {
        let msg: WsServerMessage;
        try {
          const raw: unknown = JSON.parse(e.data as string);
          msg = validateWsMessage(raw);
        } catch (err) {
          if (err instanceof WsValidationError) {
            console.warn("[ws] invalid message:", err.errors);
            return;
          }
          if (err instanceof SyntaxError) {
            return; // Ignore non-JSON frames
          }
          throw err;
        }

        switch (msg.type) {
          case "connected": {
            if (handshakeTimer) {
              clearTimeout(handshakeTimer);
              handshakeTimer = null;
            }
            // Reset backoff here (not in onopen) — only a fully completed handshake should reset retry delay
            backoffRef.current = INITIAL_BACKOFF_MS;

            const isReconnect = hasConnectedRef.current;
            useAppStore.getState().handleWsConnected(msg.data, isReconnect);

            if (isReconnect) {
              // Invalidate all TanStack Query caches so data is re-fetched after reconnect
              void queryClient.invalidateQueries();
            } else {
              hasConnectedRef.current = true;
            }

            // Subscribe to log streaming on every connect/reconnect
            socket.send(buildSubscribePayload(currentLogLevel));

            // Let the store change the level on this socket
            useAppStore.getState().setSendLogLevel((level: string) => {
              currentLogLevel = level;
              if (socket.readyState === WebSocket.OPEN) {
                socket.send(buildSubscribePayload(level));
              }
            });
            break;
          }

          case "app_status_changed":
            useAppStore.getState().updateAppStatus(
              msg.data.app_key,
              {
                status: msg.data.status,
                status_revision: msg.data.status_revision,
                instance_name: msg.data.instance_name,
                previous_status: msg.data.previous_status,
                class_name: msg.data.class_name,
                exception: msg.data.exception,
                exception_type: msg.data.exception_type,
                needs_restart: msg.data.needs_restart ?? null,
              },
              { app_status: msg.data.app_status, status_revision: msg.data.status_revision },
            );
            break;

          case "log_hint":
            useAppStore.getState().incrementLogHint();
            break;

          case "service_status":
            useAppStore.getState().updateServiceStatus(msg.data.resource_name, {
              resource_name: msg.data.resource_name,
              status: msg.data.status,
              previous_status: msg.data.previous_status,
              exception: msg.data.exception,
              ready: msg.data.ready ?? false,
              ready_phase: msg.data.ready_phase ?? null,
            });
            break;

          case "execution_completed":
            useAppStore.getState().setExecutionCompleted(msg.data);
            break;

          case "connectivity":
            // The hassette-to-HA link changed. The payload only carries `connected`; the
            // aggregated system status (overall status, websocket_connected, boot_issues) lives
            // behind /health, so refetch it rather than patching a partial copy here.
            void queryClient.invalidateQueries({ queryKey: queryKeys.systemStatus() });
            break;

          case "apps_changed":
            // Signal-only message (no payload) — a full app load/reload pass completed.
            // Refetch every manifest-backed query instead of trusting whatever's cached.
            void queryClient.invalidateQueries({ queryKey: queryKeys.manifests() });
            void queryClient.invalidateQueries({ queryKey: queryKeys.manifest.prefix() });
            void queryClient.invalidateQueries({ queryKey: queryKeys.appGrid() });
            // An instance that started or stopped changes which of its settings are known.
            void queryClient.invalidateQueries({ queryKey: queryKeys.appConfigs() });
            void queryClient.invalidateQueries({ queryKey: queryKeys.systemStatus() });
            // A reloaded app can register different handlers and jobs.
            void queryClient.invalidateQueries({ queryKey: queryKeys.listenersForJump() });
            void queryClient.invalidateQueries({ queryKey: queryKeys.jobsForJump() });
            break;

          case "config_read":
            // Signal-only: the config was read again, and applied or rejected.
            void queryClient.invalidateQueries({ queryKey: queryKeys.systemStatus() });
            void queryClient.invalidateQueries({ queryKey: queryKeys.config() });
            void queryClient.invalidateQueries({ queryKey: queryKeys.appConfigs() });
            break;

          case "entity_state_changed":
            // No page renders declared entities yet, so there is nothing to update (#4387 adds a consumer).
            break;

          default: {
            const _exhaustive: never = msg;
            void _exhaustive;
            break;
          }
        }
      };

      socket.onclose = () => {
        if (handshakeTimer) {
          clearTimeout(handshakeTimer);
          handshakeTimer = null;
        }
        // Clear the callback so stale socket references aren't used
        useAppStore.getState().setSendLogLevel(() => {});
        if (unmounted) return;
        if (!openedThisAttempt && !hasOpenedRef.current) neverOpenedAttemptsRef.current += 1;
        useAppStore.getState().setConnection(closedStatus());

        if (!openedThisAttempt) {
          // Closed before onopen ever fired for this attempt. The server rejects a bad credential
          // with an HTTP 401 on the handshake, but a browser can't read a handshake's status, so
          // it looks exactly like any other pre-open failure (no WS support on the server, a
          // transient network blip, the server still starting up). Confirm via a real HTTP
          // response before treating this as an auth rejection — a REST 401 is unambiguous.
          void confirmAuthRejection();
          return;
        }

        scheduleReconnect();
      };

      socket.onerror = () => {
        socket.close();
      };

      async function confirmAuthRejection() {
        // Bound the check so a stalled request can't leave the socket disconnected forever —
        // `scheduleReconnect` must still run even if the server never responds.
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), AUTH_CHECK_TIMEOUT_MS);
        try {
          await getSystemStatus(controller.signal);
        } catch (err) {
          if (unmounted) return;
          if (handleUnauthorized(err, navigateRef.current)) return;
        } finally {
          clearTimeout(timeoutId);
        }
        // Either the check succeeded (still authenticated — the WS failure wasn't an auth
        // problem) or it failed for a non-auth reason (network error, 5xx, or the bounded
        // timeout above firing). Neither confirms a rejected handshake, so retry like any
        // other connection failure.
        if (!unmounted) scheduleReconnect();
      }
    }

    function closedStatus(): ConnectionStatus {
      if (hasConnectedRef.current) return "reconnecting";
      if (!hasOpenedRef.current && neverOpenedAttemptsRef.current >= UNREACHABLE_ATTEMPT_THRESHOLD) {
        return "unreachable";
      }
      return "disconnected";
    }

    function scheduleReconnect() {
      const base = Math.min(backoffRef.current, MAX_BACKOFF_MS);
      backoffRef.current = base * BACKOFF_MULTIPLIER;
      reconnectTimerRef.current = setTimeout(connect, jitteredDelay(base));
    }

    connect();

    return () => {
      unmounted = true;
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      wsRef.current?.close();
      useAppStore.getState().setConnection("disconnected");
    };
  }, [queryClient]);
}
