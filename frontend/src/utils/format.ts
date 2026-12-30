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

/** Format a Unix timestamp as a relative time string (e.g., "2m ago", "in 8m"). */
export function formatRelativeTime(ts: number): string {
  const now = Date.now() / MS_PER_SECOND;
  const diff = now - ts;
  if (diff < 0) {
    const abs = -diff;
    if (abs < SECONDS_PER_MINUTE) return "in <1m";
    if (abs < SECONDS_PER_HOUR) return `in ${Math.floor(abs / SECONDS_PER_MINUTE)}m`;
    if (abs < SECONDS_PER_DAY) return `in ${Math.floor(abs / SECONDS_PER_HOUR)}h`;
    return `in ${Math.floor(abs / SECONDS_PER_DAY)}d`;
  }
  if (diff < SECONDS_PER_MINUTE) return "just now";
  if (diff < SECONDS_PER_HOUR) return `${Math.floor(diff / SECONDS_PER_MINUTE)}m ago`;
  if (diff < SECONDS_PER_DAY) return `${Math.floor(diff / SECONDS_PER_HOUR)}h ago`;
  return `${Math.floor(diff / SECONDS_PER_DAY)}d ago`;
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
