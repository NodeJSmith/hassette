/**
 * Hassette's parts, by what they do: the Config page groups settings by them, and Diagnostics groups services and
 * counters. The server owns the list, its order and its words (`src/hassette/parts.py`).
 */

import { PARTS, SERVICE_IF_BROKEN } from "./hassette-parts.generated";

export type HassettePart = (typeof PARTS)[number]["name"];

interface PartInfo {
  name: HassettePart;
  /** Null for a part no service belongs to. */
  services: { does: string; ifBroken: string } | null;
  /** What its settings decide; null for a part that has none. */
  settings: string | null;
  countsNote: string | null;
}

export const HASSETTE_PARTS: readonly PartInfo[] = PARTS;

/** The parts that hold services, which are the ones Diagnostics shows. */
export const SERVICE_PARTS = PARTS.filter((part) => part.services !== null);

export const findServicePart = (name: string | null | undefined) => SERVICE_PARTS.find((part) => part.name === name);

/** What a failed service means for apps. */
export function ifBroken(service: string, part: string | null | undefined): string {
  const own: Partial<Record<string, string>> = SERVICE_IF_BROKEN;
  return own[service] ?? findServicePart(part)?.services.ifBroken ?? "";
}
