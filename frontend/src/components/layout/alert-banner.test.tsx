import { render } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { createSystemStatus } from "../../test/factories";
import { createWouterMock } from "../../test/mock-wouter";
import { renderWithAppState } from "../../test/render-helpers";
import { server } from "../../test/server";
import { AlertBanner, ConfigRejectedBanner, TelemetryDegradedBanner } from "./alert-banner";

vi.mock("wouter", () => createWouterMock());

describe("AlertBanner", () => {
  it("renders nothing when no failed apps", () => {
    const { container } = render(<AlertBanner failedApps={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it("renders alert when one app has failed", () => {
    const { getByTestId, getByText } = render(
      <AlertBanner failedApps={[{ app_key: "my_app", error_message: "crash" }]} />,
    );
    expect(getByTestId("alert-banner")).not.toBeNull();
    expect(getByText("1 app failed")).toBeDefined();
  });

  it("renders plural heading when multiple apps fail", () => {
    const { getByText } = render(
      <AlertBanner
        failedApps={[
          { app_key: "app_a", error_message: null },
          { app_key: "app_b", error_message: null },
        ]}
      />,
    );
    expect(getByText("2 apps failed")).toBeDefined();
  });

  it("renders app_key as link", () => {
    const { container } = render(<AlertBanner failedApps={[{ app_key: "my_app", error_message: null }]} />);
    const link = container.querySelector("a[href='/apps/my_app']");
    expect(link).not.toBeNull();
    expect(link!.textContent).toBe("my_app");
  });

  it("renders error_message when provided", () => {
    const { getByText } = render(
      <AlertBanner failedApps={[{ app_key: "my_app", error_message: "NullPointerError" }]} />,
    );
    expect(getByText(/NullPointerError/)).toBeDefined();
  });

  it("does not render error span when error_message is null", () => {
    const { container } = render(<AlertBanner failedApps={[{ app_key: "my_app", error_message: null }]} />);
    expect(container.querySelector("li span")).toBeNull();
  });

  it("renders all failed apps in the list", () => {
    const { getAllByRole } = render(
      <AlertBanner
        failedApps={[
          { app_key: "app_a", error_message: "err1" },
          { app_key: "app_b", error_message: "err2" },
          { app_key: "app_c", error_message: "err3" },
        ]}
      />,
    );
    const links = getAllByRole("link");
    expect(links).toHaveLength(3);
    expect(links[0].getAttribute("href")).toBe("/apps/app_a");
    expect(links[1].getAttribute("href")).toBe("/apps/app_b");
    expect(links[2].getAttribute("href")).toBe("/apps/app_c");
  });
});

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
