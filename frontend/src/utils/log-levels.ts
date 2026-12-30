import type { LogEntry } from "@/api/endpoints";

interface LevelStyle {
  word: string;
  textClass?: string;
  /** The dot beside a line, for the levels that need finding. */
  dot: "warn" | "bad" | "none";
}

/** How each log level reads, wherever a line is shown. */
export const LOG_LEVELS: Record<LogEntry["level"], LevelStyle> = {
  CRITICAL: { word: "Critical", textClass: "text-[var(--look-bad)]", dot: "bad" },
  ERROR: { word: "Error", textClass: "text-[var(--look-bad)]", dot: "bad" },
  WARNING: { word: "Warning", textClass: "text-[var(--look-warn)]", dot: "warn" },
  INFO: { word: "Info", dot: "none" },
  DEBUG: { word: "Debug", textClass: "text-[var(--look-ink-dim)]", dot: "none" },
};
