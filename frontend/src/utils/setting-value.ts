/** How a setting's value reads, on the Config page and an app's Config tab. */

import type { SchemaNode, UiHints } from "../api/config-view-types";
import { durationWords, pluralize } from "./format";

/** What the server sends in place of a secret that is set (`MASK_SENTINEL` in `web/config_view.py`). */
export const MASKED_SECRET = "••••••••";

export const SECRET_TEXT = "Set, hidden";

export const NOT_SET_TEXT = "Not set";

/** A value the way a person would say it. */
export function valueText(value: unknown, ui: UiHints = {}): string {
  if (value === null || value === undefined || value === "") return ui.unset ?? NOT_SET_TEXT;
  // A list of lists is written as JSON below, since joining it would hide where each one ends.
  if (Array.isArray(value) && !value.some(Array.isArray)) {
    return value.length === 0 ? (ui.unset ?? "None") : value.map((item) => valueText(item)).join(", ");
  }
  if (value === MASKED_SECRET) return SECRET_TEXT;
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (typeof value === "number") {
    if (ui.unit === "seconds") return durationWords(value);
    if (ui.unit === "days") return pluralize(value, "day");
    return ui.unit ? `${value} ${ui.unit}` : String(value);
  }
  if (typeof value !== "object") return String(value);
  // A value with a secret in it says so the way a secret on its own does.
  return JSON.stringify(value).split(MASKED_SECRET).join(SECRET_TEXT);
}

/** The last part of a path, such as ".env". */
export const fileName = (path: string): string => path.split(/[\\/]/).pop() ?? path;

/** The only values a setting takes, as they're written in the config, or [] when it isn't limited to a few. */
export function allowedValues(node: SchemaNode | undefined): string[] {
  const listed = [node, ...((node?.anyOf as SchemaNode[] | undefined) ?? [])].flatMap(
    (each) => (each?.enum as unknown[] | undefined) ?? [],
  );
  return listed.filter((value) => value !== null).map(String);
}

/**
 * Two values from the server that are the same setting, whatever order their keys came in. Two hidden secrets never
 * count as the same, since nothing says whether they are.
 */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === MASKED_SECRET) return false;
  if (typeof a !== "object" || typeof b !== "object" || a === null || b === null) return a === b;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const [left, right] = [a as Record<string, unknown>, b as Record<string, unknown>];
  const keys = Object.keys(left);
  return (
    keys.length === Object.keys(right).length && keys.every((key) => key in right && sameValue(left[key], right[key]))
  );
}
