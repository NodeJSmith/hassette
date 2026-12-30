import type { KeyboardEvent, MouseEvent, ReactNode } from "react";

interface RowToggleProps {
  open: boolean;
  onToggle: () => void;
  className: string;
  /** What the closed row shows, with no links or buttons of its own. */
  children: ReactNode;
}

/** Whether someone just dragged over some of the row's text. */
function hasSelectionIn(row: HTMLElement): boolean {
  const selection = window.getSelection();
  return selection !== null && !selection.isCollapsed && selection.getRangeAt(0).intersectsNode(row);
}

/**
 * The part of a row that opens it. It's a `div` because browsers don't let text inside a `<button>` be selected.
 * Selecting text leaves the row as it is: a drag, and the later clicks of a double or triple click.
 */
export function RowToggle({ open, onToggle, className, children }: RowToggleProps) {
  function onClick(event: MouseEvent<HTMLDivElement>) {
    if (event.detail > 1 || hasSelectionIn(event.currentTarget)) return;
    onToggle();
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
