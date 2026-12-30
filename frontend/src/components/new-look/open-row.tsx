import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

interface OpenRowProps {
  open: boolean;
  onToggle: () => void;
  /** What the closed row shows. It's inside a button, so it holds no links or buttons of its own. */
  summary: ReactNode;
  /** What opens under the row. Only rendered while open. */
  children: ReactNode;
  /** The row's columns. */
  className: string;
  /** Tints the open row, for a row that stays picked rather than just open. */
  picked?: boolean;
  testId?: string;
}

/** A row in a `Panel` that opens in place. */
export function OpenRow({ open, onToggle, summary, children, className, picked = false, testId }: OpenRowProps) {
  return (
    <div className="border-t border-[var(--look-line)] first:border-t-0" data-testid={testId}>
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className={cn(
          "grid w-full cursor-pointer border-0 bg-transparent text-start text-[var(--look-ink)] hover:bg-[var(--look-hover)]",
          picked && open && "bg-[var(--look-accent-bg)] hover:bg-[var(--look-accent-bg)]",
          className,
        )}
      >
        {summary}
      </button>
      {open && children}
    </div>
  );
}
