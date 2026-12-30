/** Turns the config payload (schema, values, sources, waiting changes) into the settings the Config page lists. */

import type { ConfigRecord, SchemaNode, UiHints } from "../api/config-view-types";
import type { SystemConfig } from "../api/endpoints";
import { pluralize, SECONDS_PER_DAY, SECONDS_PER_HOUR, SECONDS_PER_MINUTE } from "../utils/format";
import { HASSETTE_PARTS, type HassettePart } from "../utils/hassette-parts";

/** What the server sends in place of a secret that is set (`MASK_SENTINEL` in `web/config_view.py`). */
export const MASKED_SECRET = "••••••••";

export const SECRET_TEXT = "Set, hidden";

const NOT_SET_TEXT = "Not set";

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
}

/** Someone set it, or a change to it is waiting for a restart. */
export const isOverride = (setting: Setting): boolean => setting.source !== null || setting.pending !== null;

const DURATIONS = [
  { seconds: SECONDS_PER_DAY, word: "day" },
  { seconds: SECONDS_PER_HOUR, word: "hour" },
  { seconds: SECONDS_PER_MINUTE, word: "minute" },
];

/** A number of seconds in the largest unit that holds it evenly: 3600 is "1 hour", 90 stays "90 seconds". */
function duration(seconds: number): string {
  const unit = DURATIONS.find((each) => seconds >= each.seconds && seconds % each.seconds === 0);
  return unit ? pluralize(seconds / unit.seconds, unit.word) : pluralize(seconds, "second");
}

/** A value the way a person would say it. */
export function valueText(value: unknown, ui: UiHints = {}): string {
  if (value === null || value === undefined || value === "") return ui.unset ?? NOT_SET_TEXT;
  if (Array.isArray(value)) return value.length === 0 ? (ui.unset ?? "None") : value.map(String).join(", ");
  if (value === MASKED_SECRET) return SECRET_TEXT;
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (typeof value === "number") {
    if (ui.unit === "seconds") return duration(value);
    if (ui.unit === "days") return pluralize(value, "day");
    return ui.unit ? `${value} ${ui.unit}` : String(value);
  }
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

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
  return HASSETTE_PARTS.find((part) => part === group) ?? "Hassette itself";
}

/** The default to show under a changed value. That it wasn't set says nothing the reader needs. */
function standardText(standard: unknown, ui: UiHints): string | null {
  if (ui.at_default) return ui.at_default;
  if (standard === undefined) return null;
  const text = valueText(standard, ui);
  return text === NOT_SET_TEXT ? null : text;
}

/** Every setting, in the order the schema declares them. */
export function settingsFrom(config: SystemConfig): Setting[] {
  const pendingByKey = new Map(config.pending_restart.map((change) => [change.key, change]));
  const props = config.config_schema.properties ?? {};

  return [...leaves(props, config.config_values, config.config_defaults)].map(({ key, node, value, standard }) => {
    const ui = node.ui ?? {};
    const source = config.config_sources[key];
    const changed = source !== undefined && source.kind !== "default" ? source : null;
    const change = pendingByKey.get(key);
    return {
      key,
      group: toPart(ui.group),
      label: ui.label ?? key,
      about: (node.description ?? "").split("\n\n")[0].replace(/\s+/g, " ").trim(),
      value: changed === null && !change && ui.at_default ? ui.at_default : valueText(value, ui),
      standard: standardText(standard, ui),
      source: changed,
      pending: change ? { ...change, next: change.secret ? "A new value" : valueText(change.new_value, ui) } : null,
    };
  });
}

/** In the order the groups list them, keeping the schema's order within a group. */
export const byPart = (settings: Setting[]): Setting[] =>
  [...settings].sort((a, b) => HASSETTE_PARTS.indexOf(a.group) - HASSETTE_PARTS.indexOf(b.group));

/** Whether a search for `find` (lower case) finds the setting by its plain name, official name, description or value. */
export function matchesSearch(setting: Setting, find: string): boolean {
  const text = [setting.label, setting.key, setting.about, setting.value, setting.pending?.next ?? ""];
  return text.join("\n").toLowerCase().includes(find);
}
