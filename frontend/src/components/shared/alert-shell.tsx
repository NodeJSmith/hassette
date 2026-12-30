import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/** Semantic tone of a banner — selects the destructive or warning token pair. */
export type AlertTone = "danger" | "warning";

// The tints a page's headline uses, so a banner above a page reads as part of it.
const TONE_CLASSES: Record<AlertTone, string> = {
  danger: "border-[var(--look-head-bad-edge)] bg-[var(--look-head-bad)]",
  warning: "border-[var(--look-head-warn-edge)] bg-[var(--look-head-warn)]",
};

interface AlertShellProps {
  tone: AlertTone;
  children: ReactNode;
  /**
   * Extra classes, merged through twMerge after the shell's own, so a conflicting utility here
   * wins: content styling (text color, size), row layout, and geometry overrides such as
   * `mb-0 rounded-sm`. Don't pass border or background classes — those come from `tone`.
   */
  className?: string;
  role?: string;
  "data-testid"?: string;
}

/**
 * Shared shell for full-width inline banners (errors, blocked apps).
 */
export function AlertShell({ tone, children, className, role, "data-testid": testId }: AlertShellProps) {
  return (
    <div
      className={cn("mb-4 rounded-xl border px-4 py-3", TONE_CLASSES[tone], className)}
      role={role}
      data-testid={testId}
    >
      {children}
    </div>
  );
}
