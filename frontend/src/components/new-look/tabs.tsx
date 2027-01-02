import { type KeyboardEvent, useEffect, useRef } from "react";
import { Link } from "wouter";

import { cn } from "@/lib/utils";

import { Dot } from "./dot";

export interface TabItem<Id extends string> {
  id: Id;
  label: string;
  href: string;
  /** Marks the tab with an amber dot. The words say why, to a screen reader and on hover. */
  attention?: string | null;
}

interface TabsProps<Id extends string> {
  /** Names the set of tabs for a screen reader. */
  label: string;
  tabs: readonly TabItem<Id>[];
  active: Id;
}

const TAB_CLASS =
  "inline-flex min-h-10 items-center py-[7px] text-[var(--look-ink-dim)] no-underline hover:text-[var(--look-ink)] hover:no-underline max-mobile:min-h-11";

/** Set by an arrow press. Opening a tab can replace the whole page, so the next tab list takes the focus back. */
let refocusActiveTab = false;

/** Arrow keys move to the next tab and open it, as a tab list does. */
function moveWithArrows(event: KeyboardEvent<HTMLDivElement>) {
  if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
  event.preventDefault();
  const tabs = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]')];
  const current = tabs.findIndex((tab) => tab.getAttribute("aria-selected") === "true");
  const step = event.key === "ArrowRight" ? 1 : -1;
  const next = tabs[(current + step + tabs.length) % tabs.length];
  refocusActiveTab = true;
  next?.focus();
  next?.click();
}

/** A row of words, the active one underlined. Each tab is a link, so it has its own address. */
export function Tabs<Id extends string>({ label, tabs, active }: TabsProps<Id>) {
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!refocusActiveTab) return;
    refocusActiveTab = false;
    list.current?.querySelector<HTMLElement>('[aria-selected="true"]')?.focus();
  }, [active]);

  return (
    <div
      ref={list}
      className="mt-3 flex gap-6 border-b border-[var(--look-edge)]"
      role="tablist"
      aria-label={label}
      onKeyDown={moveWithArrows}
    >
      {tabs.map((tab) => (
        <Link
          key={tab.id}
          href={tab.href}
          role="tab"
          id={`tab-${tab.id}`}
          aria-selected={tab.id === active}
          aria-controls={`tabpanel-${tab.id}`}
          tabIndex={tab.id === active ? 0 : -1}
          className={cn(
            TAB_CLASS,
            tab.id === active &&
              "font-semibold text-[var(--look-accent)] shadow-[inset_0_-2px] hover:text-[var(--look-accent)]",
          )}
        >
          {tab.label}
          {tab.attention && (
            <span className="ms-1.5 inline-flex" title={tab.attention}>
              <Dot tone="warn" />
              <span className="sr-only">, {tab.attention}</span>
            </span>
          )}
        </Link>
      ))}
    </div>
  );
}
