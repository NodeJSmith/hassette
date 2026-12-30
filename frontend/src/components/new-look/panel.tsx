import type { ReactNode } from "react";

/** The raised surface that holds rows. Don't put a panel inside a panel. */
export function Panel({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <div
      className="overflow-hidden rounded-[14px] bg-[var(--look-panel)] px-3 py-[3px] shadow-[var(--look-raise)] max-mobile:px-1.5"
      data-testid={testId}
    >
      {children}
    </div>
  );
}

/** What stands where a list would be when a search or filter finds nothing. */
export function NothingMatches({ children }: { children: ReactNode }) {
  return (
    <Panel testId="nothing-matches">
      <p className="m-0 max-w-[86ch] px-2 py-3.5 text-[15px] text-[var(--look-ink-dim)]">{children}</p>
    </Panel>
  );
}
