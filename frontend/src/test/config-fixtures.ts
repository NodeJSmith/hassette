/**
 * Config-page test fixtures: a small `HassetteConfig` schema and the `createSystemConfig` factory.
 */

import type { components } from "../api/generated-types";

type ConfigSchemaResponse = components["schemas"]["ConfigSchemaResponse"];

const setting = (group: string, label: string, extra: Record<string, unknown> = {}) => ({
  ui: { group, label, ...(extra.ui as Record<string, unknown> | undefined) },
  description: extra.description ?? `${label} of Hassette.`,
});

/** A small `HassetteConfig` schema, shaped as `build_config_view` serves it: one setting of each kind. */
const CONFIG_SCHEMA = {
  type: "object",
  properties: {
    base_url: setting("Home Assistant", "Address", { description: "Where Hassette finds Home Assistant." }),
    token: setting("Home Assistant", "Access token", { ui: { unset: "Not set" } }),
    database: {
      type: "object",
      properties: { retention_days: setting("History", "Keep history for", { ui: { unit: "days" } }) },
    },
    web_api: { type: "object", properties: { port: setting("Web UI and API", "Port") } },
  },
};

const DEFAULTS = {
  base_url: "http://127.0.0.1:8123",
  token: null,
  database: { retention_days: 30 },
  web_api: { port: 8126 },
};

type Overrides = Omit<Partial<ConfigSchemaResponse>, "config_values"> & {
  /** Values by dotted name, replacing the defaults. */
  config_values?: Record<string, unknown>;
};

/** Build a `ConfigSchemaResponse`: every setting at its default unless overridden. */
export function createSystemConfig({ config_values = {}, ...overrides }: Overrides = {}): ConfigSchemaResponse {
  const values = structuredClone(DEFAULTS) as Record<string, unknown>;
  for (const [key, value] of Object.entries(config_values)) {
    const path = key.split(".");
    const leaf = path.pop() ?? key;
    const holder = path.reduce((from, name) => from[name] as Record<string, unknown>, values);
    holder[leaf] = value;
  }
  return {
    config_schema: CONFIG_SCHEMA,
    config_values: values,
    config_defaults: DEFAULTS,
    config_sources: {},
    pending_restart: [],
    reload_error: null,
    last_read_at: 1_800_000_000,
    unread_files: [],
    ...overrides,
  } satisfies ConfigSchemaResponse;
}
