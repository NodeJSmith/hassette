import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export type HeadlineTone = "good" | "warn" | "bad" | "neutral" | "moment";

const TONE_CLASS: Record<HeadlineTone, string> = {
  good: "bg-[var(--look-head-good)] shadow-[inset_0_0_0_1px_var(--look-head-good-edge)]",
  warn: "bg-[var(--look-head-warn)] shadow-[inset_0_0_0_1px_var(--look-head-warn-edge)]",
  bad: "bg-[var(--look-head-bad)] shadow-[inset_0_0_0_1px_var(--look-head-bad-edge)]",
  neutral: "bg-[var(--look-head-neutral)] shadow-[inset_0_0_0_1px_var(--look-head-neutral-edge)]",
  moment: "bg-[var(--look-accent-bg)]",
};

interface HeadlineProps {
  /** The worst thing the headline reports: `bad` for a failure, `warn` for a refused call, `good` for neither.
   *  `neutral` is for an app that's stopped, whose earlier failures need nothing done now.
   *  `moment` reports nothing: it names the time a page is showing. */
  tone: HeadlineTone;
  title: ReactNode;
  /** What the title counts, listed under it. */
  children?: ReactNode;
  /** The smaller line under both. */
  detail?: ReactNode;
  /** What the headline can show on request, such as a traceback. */
  footer?: ReactNode;
}

export function Headline({ tone, title, children, detail, footer }: HeadlineProps) {
  return (
    <div
      className={cn(
        "mt-[18px] mb-[22px] rounded-2xl px-[26px] py-5 max-mobile:px-[18px] max-mobile:py-4",
        TONE_CLASS[tone],
      )}
      data-testid="headline"
      data-tone={tone}
    >
      <h1 className="m-0 max-w-[24ch] font-[family-name:var(--look-font)] text-[length:clamp(25px,3.3cqw,34px)] leading-[1.12] font-semibold tracking-[-0.022em] text-balance text-[var(--look-head-ink)]">
        {title}
      </h1>
      {children}
      {detail && (
        <p className="mt-2 mb-0 max-w-[62ch] text-[17px] leading-[1.45] text-pretty text-[var(--look-ink-detail)]">
          {detail}
        </p>
      )}
      {footer && <div className="mt-2.5">{footer}</div>}
    </div>
  );
}
