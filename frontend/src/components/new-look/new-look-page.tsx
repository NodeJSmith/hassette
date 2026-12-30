import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/** A button on a redesigned page's header, such as "Reload all". */
export const PILL_CLASS =
  "h-auto rounded-full border-[var(--look-edge)] bg-[var(--look-panel)] px-[13px] py-1.5 text-sm font-normal text-[var(--look-ink)] shadow-[var(--look-raise-small)] hover:bg-[var(--look-hover)] hover:text-[var(--look-ink)] dark:bg-[var(--look-panel)] dark:border-[var(--look-edge)] dark:hover:bg-[var(--look-hover)]";

/** The page's one filled button. */
export const MAIN_PILL_CLASS = cn(
  PILL_CLASS,
  "border-[var(--look-button)] bg-[var(--look-button)] font-semibold text-[var(--look-button-ink)] hover:bg-[var(--look-button-hover)] hover:text-[var(--look-button-ink)] dark:border-[var(--look-button)] dark:bg-[var(--look-button)] dark:hover:bg-[var(--look-button-hover)]",
);

/**
 * The frame of a redesigned page. Rendering it is how a page opts in to the new look: it sets the font and text
 * color, and the content area behind it takes the tinted page color.
 */
export function NewLookPage({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <div
      data-look="new"
      className="@container w-full max-w-[1140px] px-9 pt-6 pb-12 max-mobile:px-3.5 max-mobile:pt-3.5 max-mobile:pb-8"
      data-testid={testId}
    >
      {children}
    </div>
  );
}

/** The page's name, with its buttons at the far end. The heading that answers "what's wrong?" is `Headline`. */
export function PageTitle({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-5 gap-y-2.5">
      <p className="m-0 text-lg font-semibold">{title}</p>
      {children && <div className="flex flex-wrap gap-2">{children}</div>}
    </div>
  );
}

export function SectionHeading({ children }: { children: ReactNode }) {
  return (
    <h2 className="mt-8 mb-2.5 font-[family-name:var(--look-font)] text-[21px] text-[var(--look-ink)]">{children}</h2>
  );
}

/** The heading over one day, or one group, of a split list. */
export function DayHeading({ children }: { children: ReactNode }) {
  return (
    <h3 className="mt-[22px] mb-2 ps-2 font-[family-name:var(--look-font)] text-base text-[var(--look-ink)]">
      {children}
    </h3>
  );
}
