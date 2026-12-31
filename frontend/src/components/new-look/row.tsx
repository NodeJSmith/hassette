import { type MouseEvent, type ReactNode, useId, useRef } from "react";
import { Link } from "wouter";

import { endsTextSelection } from "@/utils/text-selection";

interface RowProps {
  /** Usually a `TriggerIcon`. */
  icon: ReactNode;
  /** The name of what the row is about. */
  title: ReactNode;
  /** The lines under the name. */
  children?: ReactNode;
  /** At the far end, stacked: a problem first, then the time. On a phone it goes under the text. */
  status?: ReactNode;
  /** Makes the whole row a link. */
  href?: string;
  testId?: string;
}

const ROW_CLASS =
  "grid w-full grid-cols-[38px_minmax(0,1fr)_200px] gap-x-4 gap-y-0.5 border-t border-[var(--look-line)] px-2 py-[9px] text-start text-[var(--look-ink)] no-underline first:border-t-0 max-mobile:grid-cols-[38px_minmax(0,1fr)]";

/** The status column at the far end of a row. */
export const ROW_STATUS_CLASS =
  "min-w-0 text-end text-[15px] text-[var(--look-ink-dim)] max-mobile:col-start-2 max-mobile:text-start [&>*]:block max-mobile:[&>*]:me-1.5 max-mobile:[&>*]:inline";

/**
 * For a table whose whole rows are clickable: a link or button that covers its row, under the row's text.
 *
 * Safari ignores `position: relative` on a `<tr>`, so the first cell holds the link or button, which is stretched to the
 * width of the table's wrapper. On a phone the rows are grids, which Safari does position, and the row holds it.
 */
export const ROW_COVER = {
  /** Around the table, exactly as wide as it. */
  wrapper: "@container",
  row: "cursor-pointer max-mobile:relative",
  firstCell: "relative max-mobile:static",
  cover: "absolute inset-0 w-[100cqw] cursor-pointer max-mobile:w-auto",
} as const;

/** A row in a `Panel`: an icon, a name with lines under it, and a status. */
export function Row({ icon, title, children, status, href, testId }: RowProps) {
  const content = (
    <>
      {icon}
      <span className="min-w-0">
        <span className="block text-[17px] font-semibold">
          <span data-row-text>{title}</span>
        </span>
        {children && (
          <span className="block text-pretty text-[var(--look-ink-dim)]">
            <span data-row-text>{children}</span>
          </span>
        )}
      </span>
      <span data-row-text className={ROW_STATUS_CLASS}>
        {status}
      </span>
    </>
  );

  if (!href) {
    return (
      <div className={ROW_CLASS} data-testid={testId}>
        {content}
      </div>
    );
  }
  return (
    <LinkRow href={href} testId={testId}>
      {content}
    </LinkRow>
  );
}

/**
 * Makes a whole row one link. The link lies under the text instead of around it, because Chrome doesn't let text
 * inside a link be selected. A click on the text is passed on to the link, unless it only finished selecting text.
 * Ctrl+click and Cmd+click are passed on too. A middle click opens a new tab only beside the text.
 */
export function useRowLink() {
  const link = useRef<HTMLAnchorElement>(null);

  function onRowClick(event: MouseEvent<HTMLElement>) {
    if (event.target === link.current || endsTextSelection(event)) return;
    const { ctrlKey, metaKey, shiftKey } = event;
    link.current?.dispatchEvent(
      new window.MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey, metaKey, shiftKey }),
    );
  }

  return { link, onRowClick };
}

function LinkRow({ href, testId, children }: { href: string; testId?: string; children: ReactNode }) {
  const { link, onRowClick } = useRowLink();
  const textId = useId();

  return (
    <div
      className={`${ROW_CLASS} relative cursor-pointer hover:bg-[var(--look-hover)]`}
      data-testid={testId}
      onClick={onRowClick}
    >
      <Link ref={link} href={href} aria-labelledby={textId} className="absolute inset-0" />
      {/* Only the text itself is above the link, so the rest of the row still has a link's right-click menu. */}
      <div
        id={textId}
        className="pointer-events-none relative col-span-full grid grid-cols-subgrid gap-y-[inherit] [&_[data-row-text]]:pointer-events-auto"
      >
        {children}
      </div>
    </div>
  );
}
