import { Fragment, type ReactNode } from "react";

import { TEXT_LINK_CLASS } from "./text-link";

export interface NotListedItem {
  key: string;
  /** The count and what it counts: "57 lines from Hassette itself", or "12 of `handler_a`". */
  text: ReactNode;
  /** Lists what was counted. */
  onSelect: () => void;
}

interface NotListedProps {
  items: readonly NotListedItem[];
  /** Words about the whole line, before the first count: "routine runs with no problems". */
  lead?: string;
}

/** The line above a list that counts what it leaves out. Nothing left out, nothing shown. */
export function NotListed({ items, lead }: NotListedProps) {
  if (items.length === 0) return null;
  return (
    <p className="mt-0 mb-2.5 text-[15px] text-[var(--look-ink-dim)]" data-testid="not-listed">
      Not listed: {lead && `${lead}, `}
      {items.map((item, index) => (
        <Fragment key={item.key}>
          {index > 0 && (index === items.length - 1 ? " and " : ", ")}
          <button type="button" className={TEXT_LINK_CLASS} onClick={item.onSelect}>
            {item.text}
          </button>
        </Fragment>
      ))}
      .
    </p>
  );
}
