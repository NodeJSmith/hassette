import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * Classes for the rows of a `ClickableTable`. A link or button lies over the whole row, under the row's text, so the
 * text can be selected.
 *
 * Safari ignores `position: relative` on a `<tr>`, so the first cell holds the link or button, which is stretched to
 * the table's width. On a phone the rows are grids, which Safari does position, and the row holds it.
 */
export const CLICKABLE = {
  row: "cursor-pointer max-mobile:relative max-mobile:grid max-mobile:grid-cols-[minmax(0,1fr)_auto_18px] max-mobile:gap-x-2.5 max-mobile:gap-y-0.5 max-mobile:px-1.5 max-mobile:py-2",
  cell: "px-2 py-[9px] align-baseline max-mobile:p-0",
  firstCell: "relative [overflow-wrap:anywhere] max-mobile:static max-mobile:w-auto",
  /** The link or button itself. */
  cover: "absolute inset-0 w-[100cqw] cursor-pointer max-mobile:w-auto",
  /** Text in a cell, which sits above the cover. */
  text: "relative",
} as const;

const HEAD_CLASS = "px-2 py-2.5 text-start text-sm font-semibold text-[var(--look-ink-dim)]";

interface ClickableTableProps {
  /** The columns' names. The last is a time, at the far end, and an unnamed one for `ChevronCell` follows it. */
  heads: readonly string[];
  /** The rows. */
  children: ReactNode;
}

/** A table in a `Panel` whose whole rows go somewhere or open. On a phone each row stacks its cells. */
export function ClickableTable({ heads, children }: ClickableTableProps) {
  return (
    // The rows' covers measure themselves against this, so it's exactly as wide as the table.
    <div className="@container">
      <table className="w-full border-collapse max-mobile:block">
        <thead className="border-b border-[var(--look-edge)] max-mobile:sr-only">
          <tr>
            {heads.map((head, index) => (
              <th key={head} className={cn(HEAD_CLASS, index === heads.length - 1 && "text-end")}>
                {head}
              </th>
            ))}
            <td />
          </tr>
        </thead>
        <tbody className="max-mobile:block">{children}</tbody>
      </table>
    </div>
  );
}

/** The last cell of a row. The arrow points down while the row is open. */
export function ChevronCell({ open = false }: { open?: boolean }) {
  return (
    <td className={cn(CLICKABLE.cell, "w-[26px] max-mobile:col-start-3 max-mobile:row-start-1 max-mobile:w-auto")}>
      <ChevronRight
        size={16}
        className={cn("inline text-[var(--look-ink-dim)]", open && "rotate-90")}
        aria-hidden="true"
      />
    </td>
  );
}
