import type { KeyboardEvent, MouseEvent, ReactNode } from "react";

import { endsTextSelection } from "@/utils/text-selection";

interface RowToggleProps {
  open: boolean;
  onToggle: () => void;
  className: string;
  /** What the closed row shows, with no links or buttons of its own. */
  children: ReactNode;
}

/**
 * The part of a row that opens it. It's a `div` because browsers don't let text inside a `<button>` be selected.
 * Selecting text leaves the row as it is: a drag, and the later clicks of a double or triple click.
 */
export function RowToggle({ open, onToggle, className, children }: RowToggleProps) {
  function onClick(event: MouseEvent<HTMLDivElement>) {
    if (!endsTextSelection(event)) onToggle();
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault(); // Space would scroll the page
    if (!event.repeat) onToggle();
  }

  return (
    <div role="button" tabIndex={0} aria-expanded={open} onClick={onClick} onKeyDown={onKeyDown} className={className}>
      {children}
    </div>
  );
}
