import type { CellData, RowData, TableFeatures } from "@tanstack/react-table";
import type { ReactNode } from "react";

/**
 * A single column filter entry: whether it is active, a label for the mobile
 * filter panel, and the filter UI content rendered in both the desktop popover
 * and the mobile consolidated panel.
 */
export interface ColumnFilter {
  active: boolean;
  label: string;
  content: ReactNode;
}

/**
 * A map from column id to its filter definition. Defined once per page and
 * consumed by both SortHeader (desktop popovers) and TableFooter (mobile panel).
 */
export type ColumnFilters = Record<string, ColumnFilter>;

// Shared column metadata fields TanStack doesn't model natively, common to
// its tables (per-cell classNames and per-cell extra props). A table file adds
// its own augmentation for fields unique to that table (`ariaLabel` for
// log-table-view) — TanStack's ColumnMeta is a single interface per program,
// so these merge.
declare module "@tanstack/react-table" {
  /* eslint-disable @typescript-eslint/no-unused-vars -- must match TanStack's ColumnMeta<TFeatures, TData, TValue> signature exactly for declaration merging */
  interface ColumnMeta<
    in out TFeatures extends TableFeatures,
    in out TData extends RowData,
    TValue extends CellData = CellData,
  > {
    /* eslint-enable @typescript-eslint/no-unused-vars */
    cellClassName?: string;
    cellProps?: (entry: TData) => Record<string, unknown>;
  }
}
