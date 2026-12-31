/** Turns the config payload (schema, values, sources, waiting changes) into the settings the Config page lists. */

import type { ConfigRecord, SchemaNode, UiHints } from "../api/config-view-types";
import type { SystemConfig } from "../api/endpoints";
import { HASSETTE_PARTS, type HassettePart } from "../utils/hassette-parts";
import { allowedValues, NOT_SET_TEXT, sameValue, valueText } from "../utils/setting-value";

export type SettingSource = SystemConfig["config_sources"][string];
export type PendingSetting = SystemConfig["pending_restart"][number];

export interface Setting {
  /** The official name, as in `hassette.toml`: `logging.log_level`. */
  key: string;
  group: HassettePart;
  label: string;
  /** The one-sentence description: the first paragraph of the field's docstring. */
  about: string;
  value: string;
  /** The default in words, when there's one worth showing under a changed value. */
  standard: string | null;
  /** Where the running value was set; null for a default. */
  source: SettingSource | null;
  pending: (PendingSetting & { next: string }) | null;
  /** Someone set it to what it would have been anyway. */
  setToDefault: boolean;
  /** The only values it takes, or [] when it isn't limited to a few. */
  allowed: string[];
}

/** Someone set it to something else than its default, or a change to it is waiting for a restart. */
export const isOverride = (setting: Setting): boolean =>
  (setting.source !== null && !setting.setToDefault) || setting.pending !== null;

const isRecord = (value: unknown): value is ConfigRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);

interface Leaf {
  key: string;
  node: SchemaNode;
  value: unknown;
  /** Undefined when the schema declares no default, as for one worked out at startup. */
  standard: unknown;
}

function* leaves(
  props: Record<string, SchemaNode>,
  values: ConfigRecord,
  defaults: ConfigRecord,
  prefix = "",
): Generator<Leaf> {
  for (const [name, node] of Object.entries(props)) {
    const key = `${prefix}${name}`;
    const value = values[name];
    const standard = defaults[name];
    if (node.properties) {
      const inner = (from: unknown) => (isRecord(from) ? from : {});
      yield* leaves(node.properties, inner(value), inner(standard), `${key}.`);
    } else {
      yield { key, node, value, standard };
    }
  }
}

function toPart(group: string | undefined): HassettePart {
  return HASSETTE_PARTS.find(({ name }) => name === group)?.name ?? "Hassette itself";
}

/** The default to show under a changed value. That it wasn't set says nothing the reader needs. */
function standardText(standard: unknown, ui: UiHints): string | null {
  if (standard === undefined) return null;
  const text = valueText(standard, ui);
  return text === NOT_SET_TEXT ? null : text;
}

/** Every setting, in the order the schema declares them. */
export function settingsFrom(config: SystemConfig): Setting[] {
  const pendingByKey = new Map(config.pending_restart.map((change) => [change.key, change]));
  const props = config.config_schema.properties ?? {};

  const all = [...leaves(props, config.config_values, config.config_defaults)];
  const byKey = new Map(all.map((leaf) => [leaf.key, leaf]));

  return all.map(({ key, node, value, standard }) => {
    const ui = node.ui ?? {};
    const source = config.config_sources[key];
    const changed = source !== undefined && source.kind !== "default" ? source : null;
    const change = pendingByKey.get(key);
    const followed = ui.follows ? byKey.get(ui.follows) : undefined;
    const from = followed ? ` (from ${followed.node.ui?.label ?? followed.key})` : "";
    return {
      key,
      group: toPart(ui.group),
      label: ui.label ?? key,
      about: (node.description ?? "").split("\n\n")[0].replace(/\s+/g, " ").trim(),
      value: changed === null && !change ? `${valueText(value, ui)}${from}` : valueText(value, ui),
      standard: followed ? `${valueText(followed.value, ui)}${from}` : standardText(standard, ui),
      source: changed,
      pending: change ? { ...change, next: change.secret ? "A new value" : valueText(change.new_value, ui) } : null,
      // One that follows another setting has no default here: the server leaves out a default worked out by a
      // `default_factory`. Set to the same value, it stops following, so it still counts as an override.
      setToDefault: changed !== null && standard !== undefined && sameValue(value, standard),
      allowed: allowedValues(node),
    };
  });
}

const partOrder = (setting: Setting): number => HASSETTE_PARTS.findIndex(({ name }) => name === setting.group);

/** In the order the groups list them, keeping the schema's order within a group. */
export const byPart = (settings: Setting[]): Setting[] => [...settings].sort((a, b) => partOrder(a) - partOrder(b));

/** Whether a search for `find` (lower case) finds the setting by its plain name, official name, description or value. */
export function matchesSearch(setting: Setting, find: string): boolean {
  const text = [setting.label, setting.key, setting.about, setting.value, setting.pending?.next ?? ""];
  return text.join("\n").toLowerCase().includes(find);
}
