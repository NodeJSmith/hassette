import { screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import type { components } from "../../api/generated-types";
import { renderWithAppState } from "../../test/render-helpers";
import { server } from "../../test/server";
import { ConfigTab } from "./config-tab";

type AppConfigResponse = components["schemas"]["AppConfigResponse"];
type Instance = components["schemas"]["AppInstanceSettings"];

const CONFIG_ENDPOINT = "/api/apps/:app_key/config";
const MASKED = "••••••••";
const FILE = { kind: "config_file" as const, name: "/config/hassette.toml" };
const DOTENV = { kind: "env_file" as const, name: "/config/.env" };
const DEFAULT = { kind: "default" as const };

const SCHEMA = {
  type: "object",
  required: ["lamp"],
  properties: {
    lamp: { type: "string", description: "The light to turn on." },
    off_after: { type: "integer", default: 10, description: "Minutes without motion." },
    api_key: { type: "string", default: null },
    log_level: { default: null, description: "How much this app logs.\n\nMore about that." },
  },
};

const instance = (name: string, values: Instance["values"], sources: Instance["sources"]): Instance => ({
  instance_name: name,
  complete: true,
  values: { instance_name: name, ...values },
  sources,
});

const HALL = instance(
  "hall",
  { lamp: "light.hall", off_after: 4, api_key: MASKED, log_level: null },
  { lamp: FILE, off_after: FILE, api_key: DOTENV, log_level: DEFAULT },
);

function renderTab(overrides: Partial<AppConfigResponse> = {}, instanceName?: string) {
  const config: AppConfigResponse = {
    app_key: "stair_lights",
    filename: "stair_lights.py",
    class_name: "StairLights",
    enabled: true,
    autostart: true,
    framework_fields: ["instance_name", "log_level", "enabled", "autostart"],
    config_schema: SCHEMA,
    instances: [HALL],
    ...overrides,
  };
  server.use(http.get(CONFIG_ENDPOINT, () => HttpResponse.json(config)));
  return renderWithAppState(<ConfigTab appKey="stair_lights" instanceName={instanceName} />);
}

const row = (name: string) => screen.getByTestId(`app-setting-${name}`);
const names = () => screen.getAllByTestId(/^app-setting-/).map((each) => each.dataset.testid?.slice(12));

describe("ConfigTab", () => {
  it("lists what someone set or the app requires first, then the rest", async () => {
    renderTab();
    await screen.findByTestId("config-tab-content");
    expect(names()).toEqual([
      "lamp",
      "off_after",
      "api_key",
      "log_level",
      "framework_log_level",
      "blocking_io_behavior",
      "autostart",
    ]);
    expect(row("off_after").textContent).toContain("Minutes without motion.4Default: 10");
  });

  it("puts fields with an order ahead of the rest", async () => {
    const properties = { ...SCHEMA.properties, off_after: { ...SCHEMA.properties.off_after, ui: { order: 1 } } };
    renderTab({ config_schema: { ...SCHEMA, properties } });
    await screen.findByTestId("config-tab-content");
    expect(names().slice(0, 2)).toEqual(["off_after", "lamp"]);
  });

  it("hides a secret and says when it wasn't set in the config file", async () => {
    renderTab();
    await screen.findByTestId("config-tab-content");
    expect(row("api_key").textContent).toContain("Set, hidden");
    expect(row("api_key").textContent).toContain("From .env");
    expect(row("off_after").textContent).not.toContain("From");
  });

  it("keeps only the first paragraph of Hassette's own descriptions", async () => {
    renderTab();
    await screen.findByTestId("config-tab-content");
    expect(row("log_level").textContent).toContain("How much this app logs.Same as Hassette's");
  });

  it("lists each instance's value where they differ", async () => {
    const porch = instance("porch", { lamp: "light.porch", off_after: 4 }, { lamp: FILE, off_after: FILE });
    renderTab({ instances: [HALL, porch] });
    await screen.findByTestId("config-tab-content");
    expect(within(row("lamp")).getByText("porch")).toBeDefined();
    expect(row("lamp").textContent).toContain("light.porch");
    expect(row("off_after").textContent).not.toContain("porch");
  });

  it("says where each instance's value came from when they differ only in that", async () => {
    const porch = instance("porch", { lamp: "light.hall" }, { lamp: DOTENV });
    renderTab({ instances: [HALL, porch] });
    await screen.findByTestId("config-tab-content");
    expect(row("lamp").textContent).toContain("porchlight.hallFrom .env");
  });

  it("names only the instances that aren't running", async () => {
    const porch = { ...instance("porch", { lamp: "light.porch" }, { lamp: FILE }), complete: false };
    renderTab({ instances: [HALL, porch] });
    await screen.findByTestId("config-tab-content");
    expect(screen.getByTestId("config-tab-stopped").textContent).toContain("Only what porch’s config sets is known");
    expect(screen.getByTestId("config-tab-stopped").textContent).not.toContain("hall");
  });

  it("shows only the picked instance's values and sources", async () => {
    const porch = { ...instance("porch", { lamp: "light.porch" }, { lamp: DOTENV }), complete: false };
    renderTab({ instances: [HALL, porch] }, "porch");
    await screen.findByTestId("config-tab-content");
    expect(row("lamp").textContent).toContain("light.porchFrom .env");
    expect(row("lamp").textContent).not.toContain("hall");
    expect(row("api_key").textContent).not.toContain("Set, hidden");
  });

  it("says nothing about a stopped instance when a running one is picked", async () => {
    const porch = { ...instance("porch", { lamp: "light.porch" }, { lamp: FILE }), complete: false };
    renderTab({ instances: [HALL, porch] }, "hall");
    await screen.findByTestId("config-tab-content");
    expect(screen.queryByTestId("config-tab-stopped")).toBeNull();
  });

  it("says why everything is hidden when there is no schema", async () => {
    renderTab({ config_schema: null });
    await screen.findByTestId("config-tab-content");
    expect(screen.getByTestId("config-tab-content").textContent).toContain("can’t read what this app’s settings are");
  });

  it("shows an error when the request fails", async () => {
    server.use(http.get(CONFIG_ENDPOINT, () => HttpResponse.json(null, { status: 500 })));
    renderWithAppState(<ConfigTab appKey="stair_lights" />);
    await waitFor(() => expect(screen.getByTestId("config-tab-error")).toBeDefined());
  });
});
