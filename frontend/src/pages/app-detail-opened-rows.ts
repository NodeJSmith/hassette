/** Which Activity rows are open. What someone is reading stays put until they ask for something else. */

import type { UseInfiniteQueryResult, UseQueryResult } from "@tanstack/react-query";
import { useState } from "react";

import type { TimelineEntry } from "@/api/endpoints";
import type { EntityName } from "@/utils/run-description";

import {
  type ActivityRow,
  activityRows,
  findOpened,
  findRun,
  type Opened,
  openedRow,
  type PinnedRun,
  type ShownRun,
  withPinned,
} from "./app-detail-activity-model";

/** Whether a query's answer is for what's asked now: not the previous range's, nor a cached one being asked for again. */
export function isSettled(query: UseQueryResult | UseInfiniteQueryResult): boolean {
  return !query.isPending && !query.isPlaceholderData && (query.isFetchedAfterMount || !query.isFetching);
}

interface OpenedRowsInput {
  listed: readonly TimelineEntry[];
  /** The run to open by itself. */
  pinned: PinnedRun | null;
  /** Lists `pinned` even when `listed` leaves it out. */
  addPinned: boolean;
  name: EntityName;
  /** The time range asked for. */
  scopeKey: string;
  /** `listed` and `pinned` both answer for `scopeKey`, rather than still being the previous range's. */
  settled: boolean;
  /** Where the range starts now. */
  since: () => number | null;
  /** Each failure is listed once, with its repeats, so one without any happened once. */
  folded: boolean;
}

interface View {
  /** The range `opened` belongs to, or `null` before the first one loads. */
  scopeKey: string | null;
  /** The run that opened by itself, kept while newer ones arrive. */
  pinned: PinnedRun | null;
  opened: Opened[];
  /** The reader opened or closed a row, so no other opens by itself. */
  byReader: boolean;
}

export function useOpenedRows({ listed, pinned, addPinned, name, scopeKey, settled, since, folded }: OpenedRowsInput) {
  const [view, setView] = useState<View>({ scopeKey: null, pinned: null, opened: [], byReader: false });
  const newScope = view.scopeKey !== scopeKey;
  const pin = (newScope ? null : view.pinned) ?? pinned;
  const { entries, openId } = withPinned(listed, pin, addPinned);
  const rows = activityRows(entries, name);
  const pinnedRow = openId ? findRun(rows, openId) : null;
  const open = (row: ActivityRow, runId?: string | null) => openedRow(row, { since: since(), folded, runId });

  // State is set while rendering so the list never shows without its open row. Each case ends itself: `scopeKey` then
  // matches, or `opened` is no longer empty.
  const firstToOpen = !view.byReader && view.opened.length === 0 && pinnedRow !== null;
  if (settled && (newScope || firstToOpen)) {
    let opened = pinnedRow ? [open(pinnedRow, openId)] : [];
    if (view.byReader) {
      // A row the reader left open starts over on its latest run, since runs are counted within the range.
      const keys = new Set(view.opened.map((previous) => findOpened(rows, previous)));
      opened = rows.filter((row) => keys.has(row.key)).map((row) => open(row));
    }
    setView({ ...view, scopeKey, pinned: pinnedRow ? pin : null, opened });
  }

  const openRows = new Map<string, Opened>();
  for (const opened of view.opened) {
    const key = findOpened(rows, opened);
    if (key !== null) openRows.set(key, opened);
  }
  const toggle = (row: ActivityRow) => {
    const others = view.opened.filter((opened) => findOpened(rows, opened) !== row.key);
    setView({ ...view, opened: openRows.has(row.key) ? others : [...others, open(row)], byReader: true });
  };
  const showRun = (row: ActivityRow, shown: ShownRun | null) => {
    const opened = view.opened.map((other) => (findOpened(rows, other) === row.key ? { ...other, shown } : other));
    setView({ ...view, opened });
  };
  return { rows, openRows, toggle, showRun };
}
