import { fireEvent, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { createSystemConfig } from "../test/config-fixtures";
import { createSystemStatus } from "../test/factories";
import { renderWithAppState } from "../test/render-helpers";
import { server } from "../test/server";
import { ConfigPage } from "./config";

vi.mock("../components/shared/spinner", () => ({
  Spinner: () => <div data-testid="spinner" />,
}));

type ConfigOverrides = Parameters<typeof createSystemConfig>[0];

async function renderConfig(overrides: ConfigOverrides = {}) {
  server.use(http.get("/api/config", () => HttpResponse.json(createSystemConfig(overrides))));
  const view = renderWithAppState(<ConfigPage />);
  await view.findByTestId("config-search");
  return view;
}

const headline = (view: { getByTestId: (id: string) => HTMLElement }) => view.getByTestId("headline");

const FILE_SOURCE = { kind: "config_file" as const, name: "/config/hassette.toml" };
const OWN_ADDRESS = { base_url: "http://ha.local:8123" };

describe("ConfigPage headline", () => {
  it("says the latest settings are in use and how many are overridden", async () => {
    const view = await renderConfig({ config_values: OWN_ADDRESS, config_sources: { base_url: FILE_SOURCE } });
    expect(view.queryByTestId("headline")).toBeNull();
    expect(view.getByTestId("config-in-use").textContent).toContain("Hassette is using your latest settings");
    expect(view.getByTestId("config-in-use").textContent).toContain("1 of its 4 settings are overridden.");
  });

  it("reports a rejected edit ahead of anything else, with the file and the mistake", async () => {
    const view = await renderConfig({
      reload_error: {
        message: "web_api.port: not a number",
        rejected_at: 1_800_000_000,
        file: "/config/hassette.toml",
        file_saved_at: 1_800_000_000,
      },
    });
    expect(headline(view).dataset.tone).toBe("bad");
    expect(headline(view).textContent).toContain("Your last edit isn't being used.");
    expect(headline(view).textContent).toContain("hassette.toml has a mistake");
    expect(view.getByTestId("config-mistake").textContent).toContain("web_api.port: not a number");
  });

  it("lists an edit that isn't in use with the button that loads it, and doesn't claim the latest settings", async () => {
    server.use(
      http.get("/api/health", () =>
        HttpResponse.json(
          createSystemStatus({ unread_files: [{ file: "/config/hassette.toml", saved_at: 1_800_000_000 }] }),
        ),
      ),
    );
    const view = await renderConfig();
    const strip = within(await view.findByTestId("unread-edits"));
    expect(strip.getByText("hassette.toml has edits that aren’t in use.")).toBeDefined();
    expect(strip.getByRole("button", { name: "Reload changed" })).toBeDefined();
    expect(view.queryByTestId("config-in-use")).toBeNull();
    expect(view.getByTestId("config-last-read").textContent).toContain("Hassette last read its settings");
  });

  it("says the settings were read at startup when it doesn't know a later time", async () => {
    server.use(
      http.get("/api/health", () =>
        HttpResponse.json(createSystemStatus({ unread_files: [{ file: "/config/hassette.toml", saved_at: null }] })),
      ),
    );
    const view = await renderConfig({ last_read_at: null });
    const lastRead = await view.findByTestId("config-last-read");
    expect(lastRead.textContent).toContain("Hassette last read its settings when it started.");
  });

  it("reports a change that needs a restart, and shows the new value under the old", async () => {
    const view = await renderConfig({
      pending_restart: [
        {
          key: "web_api.port",
          old_value: 8126,
          new_value: 9000,
          secret: false,
          changed_at: 1_800_000_000,
          source: FILE_SOURCE,
        },
      ],
    });
    expect(headline(view).textContent).toContain("1 change needs a restart.");
    expect(headline(view).textContent).toContain("You changed Port");
    const row = view.getByTestId("setting-web_api.port");
    expect(row.textContent).toContain("8126");
    expect(row.textContent).toContain("9000 after a restart");
  });
});

describe("ConfigPage lists", () => {
  it("lists overrides open, with the default under the value and a secret hidden", async () => {
    const view = await renderConfig({
      config_values: { "database.retention_days": 14, token: "••••••••" },
      config_sources: {
        "database.retention_days": FILE_SOURCE,
        token: { kind: "env_file" as const, name: "/config/.env" },
      },
    });
    const overrides = within(view.getByTestId("config-overrides"));
    expect(overrides.getByTestId("setting-database.retention_days").textContent).toContain("14 daysDefault: 30 days");
    expect(overrides.getByTestId("setting-token").textContent).toContain("Set, hidden");
  });

  it("lists a setting set to its default with the defaults, and says it's also set", async () => {
    const view = await renderConfig({ config_sources: { "database.retention_days": FILE_SOURCE } });
    expect(view.getByTestId("config-overrides").textContent).toContain("No overrides");
    fireEvent.click(within(view.getByTestId("config-group-History")).getByRole("button"));
    const row = view.getByTestId("setting-database.retention_days");
    expect(row.textContent).toContain("30 daysAlso set in /config/hassette.toml");
  });

  it("shows what a setting that follows another comes to, and which one", async () => {
    const level = { type: "string", enum: ["DEBUG", "INFO"] };
    const config = {
      config_schema: {
        type: "object",
        properties: {
          log_level: { ...level, ui: { group: "Logs", label: "Log level" } },
          bus: { ...level, ui: { group: "Logs", label: "Bus log level", follows: "log_level" } },
          api: { ...level, ui: { group: "Logs", label: "API log level", follows: "log_level" } },
        },
      },
      config_values: { log_level: "INFO", bus: "INFO", api: "INFO" },
      config_defaults: { log_level: "INFO" },
      config_sources: { api: FILE_SOURCE },
    };
    const view = await renderConfig(config);
    // Set to the same level, it no longer follows, so it's an override.
    const overrides = within(view.getByTestId("config-overrides"));
    expect(overrides.getByTestId("setting-api").textContent).toContain("INFODefault: INFO (from Log level)");

    fireEvent.click(within(view.getByTestId("config-group-Logs")).getByRole("button"));
    const row = view.getByTestId("setting-bus");
    expect(row.textContent).toContain("INFO (from Log level)");
    fireEvent.click(within(row).getByRole("button"));
    expect(row.textContent).toContain("Can be DEBUG or INFO");
  });

  it("keeps several settings open at once", async () => {
    const view = await renderConfig({
      config_values: { ...OWN_ADDRESS, "database.retention_days": 14 },
      config_sources: { base_url: FILE_SOURCE, "database.retention_days": FILE_SOURCE },
    });
    for (const key of ["base_url", "database.retention_days"]) {
      fireEvent.click(within(view.getByTestId(`setting-${key}`)).getByRole("button"));
    }
    expect(within(view.getByTestId("config-overrides")).getAllByRole("button", { expanded: true })).toHaveLength(2);
  });

  it("opens a setting to its description, official name and where it was set", async () => {
    const view = await renderConfig({ config_values: OWN_ADDRESS, config_sources: { base_url: FILE_SOURCE } });
    const row = view.getByTestId("setting-base_url");
    fireEvent.click(within(row).getByRole("button"));
    expect(row.textContent).toContain("Where Hassette finds Home Assistant.");
    expect(row.textContent).toContain("base_url, set in /config/hassette.toml");
  });

  it("keeps the defaults in closed groups that open in place", async () => {
    const view = await renderConfig();
    const group = view.getByTestId("config-group-History");
    expect(group.textContent).toContain("1 setting");
    expect(view.queryByTestId("setting-database.retention_days")).toBeNull();
    fireEvent.click(within(group).getByRole("button"));
    expect(view.getByTestId("setting-database.retention_days").textContent).toContain("30 days");
  });

  it("searches every setting and shows the official name when only it matched", async () => {
    const view = await renderConfig({ config_values: OWN_ADDRESS, config_sources: { base_url: FILE_SOURCE } });
    fireEvent.input(view.getByTestId("config-search"), { target: { value: "retention_days" } });
    expect(view.queryByTestId("config-overrides")).toBeNull();
    expect(view.getByTestId("setting-database.retention_days").textContent).toContain("database.retention_days");
    fireEvent.input(view.getByTestId("config-search"), { target: { value: "zzz" } });
    expect(view.getByTestId("nothing-matches").textContent).toContain("No setting matches “zzz”.");
  });

  it("says when nothing is overridden", async () => {
    const view = await renderConfig();
    expect(view.getByTestId("config-overrides").textContent).toContain("No overrides");
  });
});

describe("ConfigPage loading and errors", () => {
  it("shows loading state while fetching", () => {
    server.use(http.get("/api/config", () => new Promise(() => {})));
    const { container } = renderWithAppState(<ConfigPage />);
    expect(container.querySelector("[data-testid='spinner']")).not.toBeNull();
  });

  it("shows error state on fetch failure", async () => {
    server.use(http.get("/api/config", () => HttpResponse.json(null, { status: 500 })));
    const { findByRole } = renderWithAppState(<ConfigPage />);
    const alert = await findByRole("alert");
    expect(alert.textContent).toBeTruthy();
  });
});
