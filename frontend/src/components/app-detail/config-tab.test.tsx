import { fireEvent, screen, waitFor, within } from "@testing-library/react";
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
    log_level: {
      anyOf: [{ enum: ["DEBUG", "INFO"], type: "string" }, { type: "null" }],
      default: null,
      description: "How much this app logs.\n\nMore about that.",
    },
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
    framework_fields: ["instance_name", "log_level", "framework_log_level", "blocking_io_behavior", "autostart"],
    config_schema: SCHEMA,
    instances: [HALL],
    hassette_defaults: { log_level: "INFO", framework_log_level: null, blocking_io_behavior: "warn" },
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

  it("takes the settings every app has from the server, and lists them after the app's own", async () => {
    const properties = { new_shared: { type: "string", description: "Shared.\n\nInternals." }, ...SCHEMA.properties };
    renderTab({ config_schema: { ...SCHEMA, properties }, framework_fields: ["instance_name", "new_shared"] });
    await screen.findByTestId("config-tab-content");
    expect(names().slice(-1)).toEqual(["new_shared"]);
    expect(row("new_shared").textContent).not.toContain("Internals");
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

  it("says what an unset level comes to, and that Hassette chose it", async () => {
    const unset = { log_level: null, framework_log_level: null };
    renderTab({ instances: [instance("hall", unset, { log_level: DEFAULT, framework_log_level: DEFAULT })] });
    await screen.findByTestId("config-tab-content");
    expect(row("log_level").textContent).toContain("INFO (Hassette default)");
    expect(row("framework_log_level").textContent).toContain("Varies by part of Hassette");
  });

  it("lists the allowed values once a setting is opened", async () => {
    renderTab();
    await screen.findByTestId("config-tab-content");
    expect(row("log_level").textContent).not.toContain("Can be");
    fireEvent.click(within(row("log_level")).getByRole("button"));
    expect(row("log_level").textContent).toContain("Can be DEBUG or INFO");
    expect(within(row("off_after")).queryByRole("button")).toBeNull();
  });

  it("says a default was also set in code, when it was", async () => {
    const same = instance("hall", { off_after: 10 }, { off_after: { kind: "argument" } });
    renderTab({ instances: [same] });
    await screen.findByTestId("config-tab-content");
    expect(row("off_after").textContent).toContain("Also set in the code that starts Hassette");
  });

  it("lists a setting set to its default under Defaults, and says it's also set", async () => {
    const same = instance("hall", { lamp: "light.hall", off_after: 10 }, { lamp: FILE, off_after: FILE });
    renderTab({ instances: [same] });
    await screen.findByTestId("config-tab-content");
    expect(names().slice(0, 2)).toEqual(["lamp", "off_after"]);
    expect(row("off_after").textContent).toContain("10Also set in hassette.toml");
    expect(row("off_after").textContent).not.toContain("Default:");
    expect(row("off_after").compareDocumentPosition(screen.getByText("Defaults"))).toBe(
      Node.DOCUMENT_POSITION_PRECEDING,
    );
  });

  it("keeps a setting under Overrides when only one instance has it at the default", async () => {
    const porch = instance("porch", { lamp: "light.porch", off_after: 10 }, { lamp: FILE, off_after: FILE });
    renderTab({ instances: [HALL, porch] });
    await screen.findByTestId("config-tab-content");
    expect(row("off_after").compareDocumentPosition(screen.getByText("Defaults"))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
  });

  it("keeps only the first paragraph of Hassette's own descriptions", async () => {
    renderTab();
    await screen.findByTestId("config-tab-content");
    expect(row("log_level").textContent).toContain("How much this app logs.INFO");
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
