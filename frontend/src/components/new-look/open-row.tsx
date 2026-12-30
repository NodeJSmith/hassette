import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

import { RowToggle } from "./row-toggle";

interface OpenRowProps {
  open: boolean;
  onToggle: () => void;
  /** What the closed row shows. It opens the row, so it holds no links or buttons of its own. */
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
      <RowToggle
        open={open}
        onToggle={onToggle}
        className={cn(
          "grid cursor-pointer hover:bg-[var(--look-hover)]",
          picked && open && "bg-[var(--look-accent-bg)] hover:bg-[var(--look-accent-bg)]",
          className,
        )}
      >
        {summary}
      </RowToggle>
      {open && children}
    </div>
  );
}
