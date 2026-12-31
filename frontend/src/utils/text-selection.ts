import type { MouseEvent } from "react";

/**
 * Whether a click only finished selecting text in the row it landed on: the end of a drag, or a later click of a
 * double or triple click. A click from the keyboard or a screen reader has a `detail` of 0 and never counts.
 */
export function endsTextSelection(event: MouseEvent<HTMLElement>): boolean {
  if (event.detail === 0) return false;
  if (event.detail > 1) return true;
  const selection = window.getSelection();
  return selection !== null && !selection.isCollapsed && selection.getRangeAt(0).intersectsNode(event.currentTarget);
}
