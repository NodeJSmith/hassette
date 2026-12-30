import type { ReactNode } from "react";
import { Link } from "wouter";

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

/** A row in a `Panel`: an icon, a name with lines under it, and a status. */
export function Row({ icon, title, children, status, href, testId }: RowProps) {
  const content = (
    <>
      {icon}
      <span className="min-w-0">
        <span className="block text-[17px] font-semibold">{title}</span>
        {children && <span className="block text-pretty text-[var(--look-ink-dim)]">{children}</span>}
      </span>
      <span className={ROW_STATUS_CLASS}>{status}</span>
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
    <Link href={href} className={`${ROW_CLASS} hover:bg-[var(--look-hover)] hover:no-underline`} data-testid={testId}>
      {content}
    </Link>
  );
}
