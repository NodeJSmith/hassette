import { createContext, type ReactNode, useContext } from "react";
import { createPortal } from "react-dom";
import { Link } from "wouter";

/**
 * The element at the start of the top bar that `BackLink` renders into. `undefined` means there's no shell around
 * the page (a page test), and `null` that the shell hasn't mounted the element yet.
 */
export const TopBarSlotContext = createContext<HTMLElement | null | undefined>(undefined);

/** A page's way back, shown at the start of the top bar in place of the breadcrumbs: `‹ Apps`. */
export function BackLink({ href, children }: { href: string; children: ReactNode }) {
  const slot = useContext(TopBarSlotContext);
  const link = (
    <Link href={href} className="whitespace-nowrap text-primary no-underline hover:underline">
      <span aria-hidden="true">‹ </span>
      {children}
    </Link>
  );

  if (slot === undefined) return link;
  return slot === null ? null : createPortal(link, slot);
}
