import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { createSystemStatus } from "../../test/factories";
import { createWouterMock } from "../../test/mock-wouter";
import { renderWithAppState } from "../../test/render-helpers";
import { server } from "../../test/server";
import { ConfigRejectedBanner, TelemetryDegradedBanner } from "./alert-banner";

vi.mock("wouter", () => createWouterMock());

describe("TelemetryDegradedBanner", () => {
  it("renders nothing when telemetryDegraded is false", () => {
    const { container } = renderWithAppState(<TelemetryDegradedBanner />, {
      storeOverrides: { telemetryDegraded: false },
    });
    expect(container.firstChild).toBeNull();
  });

  it("renders banner when telemetryDegraded is true", () => {
    const { getByTestId } = renderWithAppState(<TelemetryDegradedBanner />, {
      storeOverrides: { telemetryDegraded: true },
    });
    expect(getByTestId("telemetry-degraded-banner")).toBeDefined();
  });

  it("shows drop count when non-zero", () => {
    const { getByText } = renderWithAppState(<TelemetryDegradedBanner />, {
      storeOverrides: { telemetryDegraded: true, droppedOverflow: 10, droppedExhausted: 5 },
    });
    expect(getByText(/15 events dropped/)).toBeDefined();
  });

  it("has role=alert for screen reader announcement", () => {
    const { container } = renderWithAppState(<TelemetryDegradedBanner />, {
      storeOverrides: { telemetryDegraded: true },
    });
    const banner = container.querySelector("[role='alert']");
    expect(banner).not.toBeNull();
  });
});

describe("ConfigRejectedBanner", () => {
  it("shows the mistake and its file while a rejection stands", async () => {
    server.use(
      http.get("/api/health", () =>
        HttpResponse.json(
          createSystemStatus({
            config_reload_error: {
              message: "web_api.port: not a number",
              rejected_at: 0,
              file: "/config/hassette.toml",
              file_saved_at: 0,
            },
          }),
        ),
      ),
    );

    const { findByTestId } = renderWithAppState(<ConfigRejectedBanner />);

    const banner = await findByTestId("config-rejected-banner");
    expect(banner.textContent).toContain("web_api.port: not a number");
    expect(banner.textContent).toContain("/config/hassette.toml");
  });
});
