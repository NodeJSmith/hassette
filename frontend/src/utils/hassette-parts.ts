/**
 * Hassette's parts, by what they do: the Config page groups settings by them, and Diagnostics groups services and
 * counters. The server owns the list, its order and its words (`src/hassette/parts.py`).
 */

import { FREEZES, PARTS, SERVICE_IF_BROKEN } from "./hassette-parts.generated";

export { FREEZES };

/** What the pages call a part. The API names it by its `id` instead, which `HassettePart` is in the server's code. */
export type PartName = (typeof PARTS)[number]["name"];

interface PartInfo {
  id: string;
  name: PartName;
  /** What Diagnostics says about the part's services; null for a part that has none. */
  diagnostics: { does: string; ifBroken: string } | null;
  /** What its settings decide; null for a part that has none. */
  settingsAbout: string | null;
  countsNote: string | null;
}

/** Every part, in the order pages list them. */
export const HASSETTE_PARTS: readonly PartInfo[] = PARTS;

/** The ones Diagnostics shows. Filtered from the generated list, whose exact types rule out a null `diagnostics`. */
export const DIAGNOSTICS_PARTS = PARTS.filter((part) => part.diagnostics !== null);

export const findDiagnosticsPartByName = (name: string | null | undefined) =>
  DIAGNOSTICS_PARTS.find((part) => part.name === name);

/** The part the API means by `id`, or undefined for one Diagnostics doesn't show or this page doesn't know. */
export const findDiagnosticsPartById = (id: string | null | undefined) =>
  DIAGNOSTICS_PARTS.find((part) => part.id === id);

/** What a failed service means for apps. */
export function ifBroken(service: string, part: PartName | undefined): string {
  // Widened so that any service's name can look itself up.
  const byService: Partial<Record<string, string>> = SERVICE_IF_BROKEN;
  return byService[service] ?? findDiagnosticsPartByName(part)?.diagnostics.ifBroken ?? "";
}
