import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { WS_PATH } from "../../api/endpoints";
import { resolveWsUrl } from "../../lib/base-path";
import { createSystemStatus } from "../../test/factories";
import { createWouterMock } from "../../test/mock-wouter";
import { renderWithAppState } from "../../test/render-helpers";
import { server } from "../../test/server";
import { ConnectionIndicator, TelemetryIndicators } from "./system-health";

vi.mock("wouter", () => createWouterMock());

function withHomeAssistant(connected: boolean) {
  server.use(http.get("/api/health", () => HttpResponse.json(createSystemStatus({ websocket_connected: connected }))));
}

describe("ConnectionIndicator", () => {
  it("is only a dot when both links are up, still says Connected, and links to Diagnostics", () => {
    const { getByTestId, getByRole } = renderWithAppState(<ConnectionIndicator />, {
      storeOverrides: { connection: "connected" },
    });
    expect(getByTestId("ws-indicator").getAttribute("role")).toBe("status");
    expect(getByTestId("ws-indicator").textContent).toBe("Connected");
    expect(getByTestId("health-label").className).toBe("sr-only");
    expect(getByTestId("ws-indicator").getAttribute("title")).toBe("Connected");
    expect(getByRole("link").getAttribute("href")).toBe("/diagnostics");
  });

  it("says when Hassette has lost Home Assistant", async () => {
    withHomeAssistant(false);
    const { findByText } = renderWithAppState(<ConnectionIndicator />, {
      storeOverrides: { connection: "connected" },
    });
    expect(await findByText("No Home Assistant")).toBeDefined();
  });

  it.each([
    ["connecting", "Connecting..."],
    ["reconnecting", "Reconnecting to Hassette..."],
    ["disconnected", "Not connected to Hassette"],
    ["unreachable", "Can't reach Hassette"],
  ] as const)("reports the browser's own link when it is %s", (connection, label) => {
    // Whatever was last heard about Home Assistant can't be trusted while Hassette is out of reach.
    withHomeAssistant(false);
    const { getByTestId } = renderWithAppState(<ConnectionIndicator />, { storeOverrides: { connection } });
    expect(getByTestId("health-label").textContent).toBe(label);
    expect(getByTestId("health-label").className).not.toContain("sr-only");
  });

  it("shows the WebSocket URL being tried only while unreachable", () => {
    const { getByTestId, queryByTestId, unmount } = renderWithAppState(<ConnectionIndicator />, {
      storeOverrides: { connection: "unreachable" },
    });
    const url = resolveWsUrl(WS_PATH);
    expect(getByTestId("ws-url").textContent).toBe(url);
    expect(getByTestId("ws-indicator").getAttribute("title")).toBe(`Can't reach ${url}`);
    unmount();

    renderWithAppState(<ConnectionIndicator />, { storeOverrides: { connection: "disconnected" } });
    expect(queryByTestId("ws-url")).toBeNull();
  });
});

describe("TelemetryIndicators", () => {
  it("renders nothing while there is no trouble", () => {
    const { container } = renderWithAppState(<TelemetryIndicators />, { storeOverrides: { connection: "connected" } });
    expect(container.textContent).toBe("");
  });

  it("shows a degraded database only while connected", () => {
    const { getByText, unmount } = renderWithAppState(<TelemetryIndicators />, {
      storeOverrides: { connection: "connected", telemetryDegraded: true },
    });
    expect(getByText("database degraded")).toBeDefined();
    unmount();

    const { queryByText } = renderWithAppState(<TelemetryIndicators />, {
      storeOverrides: { connection: "disconnected", telemetryDegraded: true },
    });
    expect(queryByText("database degraded")).toBeNull();
  });

  it("sums the drop counters", () => {
    const { getByTestId } = renderWithAppState(<TelemetryIndicators />, {
      storeOverrides: { droppedOverflow: 1, droppedExhausted: 2, droppedShutdown: 1 },
    });
    expect(getByTestId("dropped-events-indicator").textContent).toBe("4 dropped");
  });

  it("counts error handler failures", () => {
    const { getByTestId } = renderWithAppState(<TelemetryIndicators />, {
      storeOverrides: { errorHandlerFailures: 2 },
    });
    expect(getByTestId("error-handler-failures-indicator").textContent).toBe("2 handler errors");
  });
});
