/** Turns an app's config payload into the settings its Config tab lists: one per name, across its instances. */

import type { SchemaNode } from "../../api/config-view-types";
import type { AppConfigData } from "../../api/endpoints";
import { allowedValues, NOT_SET_TEXT, sameValue, valueText } from "../../utils/setting-value";

type Instance = AppConfigData["instances"][number];
type Source = Instance["sources"][string];

/** Every app has these, whatever its author declared. They're listed after the app's own. */
const EVERY_APP = ["log_level", "framework_log_level", "blocking_io_behavior", "autostart"];
/** Names the instance, so it isn't a setting to list. */
const NOT_LISTED = ["instance_name"];

export interface InstanceValue {
  instance: string;
  text: string;
  /** Where this instance's value was set, when that isn't the config file. */
  elsewhere: Source | null;
}

export interface AppSetting {
  /** The name in code, which the app's author chose. */
  name: string;
  /** What the app's author wrote about it, or "". */
  about: string;
  /** One entry when every instance agrees on the value and where it came from; otherwise one per instance. */
  values: InstanceValue[];
  /** Someone set it to something else than its default. */
  set: boolean;
  /** Where someone set it to what it would have been anyway. */
  alsoSet: Source | null;
  /** The only values it takes, or [] when it isn't limited to a few. */
  allowed: string[];
  /** The app requires it, so it has no default. */
  required: boolean;
  standard: string | null;
}

/** Someone set it, or the app requires it. Either way it has no default in effect. */
export const isOverride = (setting: AppSetting): boolean => setting.set || setting.required;

const isSet = (source: Source | undefined): source is Source => source !== undefined && source.kind !== "default";

/** The description with its line wrapping undone and its paragraphs kept apart. */
const unwrapped = (text: string) =>
  text
    .split("\n\n")
    .map((paragraph) => paragraph.replace(/\s+/g, " ").trim())
    .join("\n\n");

function describe(name: string, node: SchemaNode | undefined): string {
  const text = unwrapped(node?.description ?? "");
  // Hassette's own fields go on about internals after the first paragraph.
  return EVERY_APP.includes(name) ? text.split("\n\n")[0] : text;
}

/** What an unset level or behavior comes to, for a setting that follows Hassette's own. */
function hassetteDefault(name: string, data: AppConfigData): string | null {
  if (!(name in data.hassette_defaults)) return null;
  const value = data.hassette_defaults[name];
  return value === null ? "Varies by part of Hassette" : `${value} (Hassette default)`;
}

function settingFrom(name: string, data: AppConfigData): AppSetting {
  const node = data.config_schema?.properties?.[name];
  const required = (data.config_schema?.required as string[] | undefined)?.includes(name) ?? false;
  const ui = { ...node?.ui, unset: hassetteDefault(name, data) ?? node?.ui?.unset };
  const standard = node && "default" in node ? valueText(node.default, ui) : null;

  /** For a name the server sent no value for. */
  const unsent = (instance: Instance) => {
    if (instance.complete) return "Not shown"; // a field the class leaves out of its dumps
    return standard ?? (required ? NOT_SET_TEXT : "Its default");
  };

  const values = data.instances.map((instance) => {
    const source = instance.sources[name];
    let text = unsent(instance);
    // Autostart belongs to the app's entry rather than its config, so it has neither a value nor a source here.
    if (name === "autostart") text = valueText(data.autostart);
    else if (name in instance.values) text = valueText(instance.values[name], ui);
    const elsewhere = isSet(source) && source.kind !== "config_file" ? source : null;
    return { instance: instance.instance_name, text, elsewhere };
  });
  const sources = data.instances.map((instance) => instance.sources[name]).filter(isSet);
  // An instance that sent no value for the setting gave no sign of a change, so it counts as at the default. Autostart
  // never has a value here: `set` below reads it from the app's entry.
  const atDefault =
    name !== "autostart" &&
    node !== undefined &&
    "default" in node &&
    data.instances.every((instance) => !(name in instance.values) || sameValue(instance.values[name], node.default));
  const same = (a: InstanceValue, b: InstanceValue) =>
    a.text === b.text && a.elsewhere?.kind === b.elsewhere?.kind && a.elsewhere?.name === b.elsewhere?.name;

  return {
    name,
    about: describe(name, node),
    values: values.every((value) => same(value, values[0])) ? values.slice(0, 1) : values,
    set: name === "autostart" ? !data.autostart : sources.length > 0 && !atDefault,
    alsoSet: atDefault ? (sources[0] ?? null) : null,
    allowed: allowedValues(node),
    required,
    standard: standard === NOT_SET_TEXT ? null : standard,
  };
}

/** The app's settings: its own in the order its schema declares them, then the ones every app has. */
export function appSettings(data: AppConfigData): AppSetting[] {
  const declared = Object.keys(data.config_schema?.properties ?? {});
  const written = data.instances.flatMap((instance) => Object.keys(instance.values));
  const names = [...new Set([...declared, ...written, ...EVERY_APP])].filter((name) => !NOT_LISTED.includes(name));
  // A field's `ui.order` moves it ahead of the ones declared without it.
  const order = (name: string) => data.config_schema?.properties?.[name]?.ui?.order ?? Number.MAX_SAFE_INTEGER;
  const own = names.filter((name) => !EVERY_APP.includes(name)).sort((a, b) => order(a) - order(b));

  return [...own, ...EVERY_APP].map((name) => settingFrom(name, data));
}
