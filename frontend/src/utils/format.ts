export const MS_PER_SECOND = 1000;
export const SECONDS_PER_MINUTE = 60;
export const SECONDS_PER_HOUR = 3600;
export const SECONDS_PER_DAY = 86400;

/** Pluralize a label based on count (e.g., pluralize(1, "entry", "entries") → "1 entry"). */
export function pluralize(count: number, singular: string, plural?: string): string {
  const label = count === 1 ? singular : (plural ?? `${singular}s`);
  return `${count} ${label}`;
}

/** Parse source_location "filename.py:LINE" into { filename, line }. */
export function parseSourceLocation(sourceLocation: string): { filename: string; line: number | null } {
  const colonIdx = sourceLocation.lastIndexOf(":");
  if (colonIdx <= 0) return { filename: sourceLocation, line: null };
  const filename = sourceLocation.slice(0, colonIdx);
  const lineNum = parseInt(sourceLocation.slice(colonIdx + 1), 10);
  return { filename, line: Number.isFinite(lineNum) ? lineNum : null };
}

/** Extract the last segment after the final dot (e.g. "foo.bar.Baz" → "Baz"). */
export function lastDotSegment(s: string): string {
  const idx = s.lastIndexOf(".");
  return idx === -1 ? s : s.slice(idx + 1);
}

/** The text ending as a sentence does, adding a period when it has no closing mark. */
export function sentenceEnd(text: string): string {
  return /[.!?…]$/.test(text) ? text : `${text}.`;
}

/** "a", "a and b", "a, b and c". */
export function nameList(names: readonly string[]): string {
  if (names.length < 2) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

const UNITS: readonly [number, string][] = [
  [SECONDS_PER_DAY, "day"],
  [SECONDS_PER_HOUR, "hour"],
  [SECONDS_PER_MINUTE, "minute"],
  [1, "second"],
];

/** The largest unit that holds a number of seconds evenly: 3600 is one hour, 90 stays ninety seconds. */
export function wholeUnit(seconds: number): { count: number; unit: string } {
  const [size, unit] = UNITS.find(([length]) => seconds >= length && seconds % length === 0) ?? UNITS[UNITS.length - 1];
  return { count: seconds / size, unit };
}

/** A set length of time, exactly: "1 hour", "90 seconds". A measured one is rounded by Diagnostics' `words.ts`. */
export function durationWords(seconds: number): string {
  const { count, unit } = wholeUnit(seconds);
  return pluralize(count, unit);
}
