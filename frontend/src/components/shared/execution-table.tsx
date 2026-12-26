import {
  type Cell,
  type CellData,
  type ColumnDef,
  flexRender,
  type Row,
  type RowData,
  type Table as TanStackTable,
  type TableFeatures,
  tableFeatures,
  useTable,
} from "@tanstack/react-table";
import { useState } from "react";
import { useLocation } from "wouter";

import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";

import type { components } from "../../api/generated-types";
import { useRovingTabIndex } from "../../hooks/use-roving-tab-index";
import { executionPath, type HandlerKind } from "../../utils/app-routes";
import { STATUS_SHAPE_SIZE } from "../../utils/constants";
import { EMPTY_PLACEHOLDER, formatDuration, formatRelativeTime, formatTimestamp } from "../../utils/format";
import { onActivateKeyDown } from "../../utils/keyboard";
import { executionStatusKind, STATUS_TONE_CLASSES, type StatusKind, TIMED_OUT_LABEL } from "../../utils/status";
import { EmptyState } from "./empty-state";
import { IconArrowRight } from "./icons";
import { ShowMoreButton } from "./show-more-button";
import { StatusShape } from "./status-shape";

// cellClassName/cellProps are declared once, shared with log-table-view.tsx,
// in table-types.ts. This file only adds the field unique to execution tables.
declare module "@tanstack/react-table" {
  /* eslint-disable @typescript-eslint/no-unused-vars -- must match TanStack's ColumnMeta<TFeatures, TData, TValue> signature exactly for declaration merging */
  interface ColumnMeta<
    in out TFeatures extends TableFeatures,
    in out TData extends RowData,
    TValue extends CellData = CellData,
  > {
    /* eslint-enable @typescript-eslint/no-unused-vars */
    headerClassName?: string;
  }
}

type ExecutionStatus = components["schemas"]["ExecutionStatus"];
type ExecutionTrigger = components["schemas"]["ExecutionTrigger"];

export type ExecutionKind = "handler" | "job";

const INITIAL_ROWS = 5;

const HEAD_CLASS =
  "sticky top-0 z-[var(--z-table-head)] bg-muted px-2 py-1 font-mono text-xs font-medium uppercase tracking-[var(--text-label-tracking)] text-muted-foreground";

const CELL_CLASS = "px-2 py-1 max-mobile:px-1 max-mobile:text-xs";

// The table is `table-fixed`, so each column's header and cell must share the same width.
const COL_STATUS_WIDTH_CLASS = "w-[18%] max-mobile:w-auto";
const COL_DURATION_WIDTH_CLASS = "w-[14%] max-mobile:w-auto";
const COL_TIME_WIDTH_CLASS = "w-[18%] max-mobile:w-auto";

// Shared by the Status label and the Time cell, which render the same monospaced,
// non-wrapping text at the same size.
const MONO_TEXT_CLASS = "font-mono text-xs whitespace-nowrap";

const STATUS_LABEL: Record<StatusKind, string> = {
  ok: "ok",
  err: "failed",
  warn: TIMED_OUT_LABEL,
  cancel: "cancelled",
  mute: "skipped",
};

export interface ExecutionRecord {
  execution_start_ts: number;
  duration_ms: number;
  status: ExecutionStatus;
  error_type: string | null;
  error_message: string | null;
  error_traceback?: string | null;
  execution_id?: string | null;
  trigger?: ExecutionTrigger | null;
  trigger_mode?: string | null;
  thread_leaked: boolean;
}

// Rows render as given, so no optional table features are registered.
const features = tableFeatures({});

// Static — no sorting/filtering/visibility, so no closures over component
// state are needed (unlike log-table-view.tsx's columns, which are rebuilt
// per render to close over sort/filter/mobile state).
const columns: ColumnDef<typeof features, ExecutionRecord, unknown>[] = [
  {
    id: "status",
    header: "Status",
    meta: { headerClassName: COL_STATUS_WIDTH_CLASS, cellClassName: COL_STATUS_WIDTH_CLASS },
    cell: ({ row }) => {
      const record = row.original;
      const statusKind = executionStatusKind(record.status);
      return (
        <div className="flex items-center gap-2">
          <StatusShape kind={statusKind} size={STATUS_SHAPE_SIZE} />
          <span
            className={cn(
              MONO_TEXT_CLASS,
              STATUS_TONE_CLASSES[statusKind],
              // Only the error label runs long enough to need clipping. Truncation is a width
              // concern rather than a tone concern, so it composes alongside the shared palette
              // instead of being folded into it.
              statusKind === "err" && "truncate",
            )}
          >
            {STATUS_LABEL[statusKind]}
          </span>
          {record.thread_leaked && (
            <Badge variant="warning" size="sm" aria-label="thread leaked past timeout">
              thread leaked
            </Badge>
          )}
          {record.trigger_mode === "manual" && (
            <Badge variant="info" size="sm" aria-label="manually triggered">
              manual
            </Badge>
          )}
        </div>
      );
    },
  },
  {
    id: "execution",
    header: "Execution",
    meta: {
      headerClassName: "[overflow-wrap:anywhere] max-mobile:hidden",
      cellClassName: "font-mono text-xs [overflow-wrap:anywhere] max-mobile:hidden",
    },
    cell: ({ row }) => row.original.execution_id ?? EMPTY_PLACEHOLDER,
  },
  {
    id: "duration",
    header: "Duration",
    meta: {
      headerClassName: COL_DURATION_WIDTH_CLASS,
      cellClassName: cn(COL_DURATION_WIDTH_CLASS, "whitespace-nowrap"),
    },
    cell: ({ row }) => formatDuration(row.original.duration_ms),
  },
  {
    id: "time",
    header: "Time",
    meta: {
      headerClassName: COL_TIME_WIDTH_CLASS,
      cellClassName: cn(COL_TIME_WIDTH_CLASS, MONO_TEXT_CLASS),
      cellProps: (record: ExecutionRecord) => ({ title: formatTimestamp(record.execution_start_ts) }),
    },
    cell: ({ row }) => formatRelativeTime(row.original.execution_start_ts),
  },
  {
    id: "detail",
    header: () => <span className="sr-only">Details</span>,
    meta: { headerClassName: "w-8", cellClassName: "text-center align-middle text-muted-foreground transition-colors" },
    // No `cell` — `ExecutionCell` below special-cases `column.id === "detail"` and never calls
    // flexRender for it (it needs the row's resolved href, not available at column-definition time).
  },
];

interface ExecutionTableProps {
  records: ExecutionRecord[];
  kind: ExecutionKind;
  tableId: string;
  appKey?: string;
  handlerKind?: HandlerKind;
  handlerId?: number;
  instanceQs?: string;
}

type DetailTarget = Pick<ExecutionTableProps, "appKey" | "handlerKind" | "handlerId" | "instanceQs">;

// A row links to its execution detail page only when every part of the route is known.
// Returns null when it isn't — which also drives the row's hover/keyboard affordances.
function detailHref(record: ExecutionRecord, target: DetailTarget): string | null {
  const { appKey, handlerKind, handlerId, instanceQs } = target;
  if (!appKey || !handlerKind || handlerId === undefined || !record.execution_id) {
    return null;
  }
  return executionPath(appKey, handlerKind, handlerId, record.execution_id) + (instanceQs ?? "");
}

function ExecutionEmptyState({ kind }: { kind: ExecutionKind }) {
  if (kind === "handler") {
    return (
      <EmptyState
        icon="◌"
        title="no invocations recorded"
        body="this handler hasn't been called yet in the current time window."
      />
    );
  }
  return <EmptyState title="no executions recorded." />;
}

function ExecutionTableHead({ table }: { table: TanStackTable<typeof features, ExecutionRecord> }) {
  return (
    <TableHeader className="[&_tr]:bg-muted">
      {table.getHeaderGroups().map((headerGroup) => (
        <TableRow key={headerGroup.id}>
          {headerGroup.headers.map((header) => (
            <TableHead
              key={header.id}
              scope="col"
              className={cn(HEAD_CLASS, header.column.columnDef.meta?.headerClassName)}
            >
              {flexRender(header.column.columnDef.header, header.getContext())}
            </TableHead>
          ))}
        </TableRow>
      ))}
    </TableHeader>
  );
}

// The "detail" column has no `cell` definition — it needs the row's resolved href, which
// isn't available at column-definition time — so it is rendered here instead of via flexRender.
function ExecutionCell({ cell, href }: { cell: Cell<typeof features, ExecutionRecord, unknown>; href: string | null }) {
  const className = cn(CELL_CLASS, cell.column.columnDef.meta?.cellClassName);

  if (cell.column.id === "detail") {
    return (
      <TableCell className={className}>
        {href && (
          <span
            className="inline-flex items-center justify-center align-middle"
            data-testid="execution-detail-indicator"
          >
            <IconArrowRight />
          </span>
        )}
      </TableCell>
    );
  }

  const cellProps = cell.column.columnDef.meta?.cellProps?.(cell.row.original) ?? {};
  return (
    <TableCell className={className} {...cellProps}>
      {flexRender(cell.column.columnDef.cell, cell.getContext())}
    </TableCell>
  );
}

interface ExecutionRowProps {
  row: Row<typeof features, ExecutionRecord>;
  kind: ExecutionKind;
  href: string | null;
  // Undefined for inert rows (no href): they have no action, so they are not roving-tabindex stops.
  tabIndex: number | undefined;
  onSelect: () => void;
  onOpenDetail: () => void;
}

function ExecutionRow({ row, kind, href, tabIndex, onSelect, onOpenDetail }: ExecutionRowProps) {
  return (
    <TableRow
      className={cn(
        "transition-colors",
        // Inset the ring: rows stack flush, so an outward ring would bleed into the neighbouring rows.
        "focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-primary focus-visible:-outline-offset-2",
        href && "cursor-pointer hover:bg-muted [&:hover_td:last-child]:text-primary",
      )}
      data-testid={kind === "handler" ? "invocation-row" : "execution-row"}
      tabIndex={tabIndex}
      role="row"
      aria-label={href ? "View execution detail" : undefined}
      data-roving-item={href ? true : undefined}
      onClick={
        href
          ? () => {
              onSelect();
              onOpenDetail();
            }
          : undefined
      }
      onKeyDown={href ? onActivateKeyDown(onOpenDetail) : undefined}
    >
      {row.getAllCells().map((cell) => (
        <ExecutionCell key={cell.id} cell={cell} href={href} />
      ))}
    </TableRow>
  );
}

interface ExecutionRowsProps extends DetailTarget {
  table: TanStackTable<typeof features, ExecutionRecord>;
  kind: ExecutionKind;
}

// Owns the roving-tabindex wiring: the table body is the roving container, each row with a
// detail href an item. Inert rows (no href) are skipped, so the hook's indices count only
// navigable rows, in DOM order.
function ExecutionRows({ table, kind, ...target }: ExecutionRowsProps) {
  const rows = table.getRowModel().rows;
  const hrefs = rows.map((row) => detailHref(row.original, target));
  const rovingIndices: (number | null)[] = [];
  let navigableCount = 0;
  for (const href of hrefs) {
    if (href) {
      rovingIndices.push(navigableCount);
      navigableCount++;
    } else {
      rovingIndices.push(null);
    }
  }
  const { containerRef, onContainerKeyDown, getTabIndex, setActiveIndex } =
    useRovingTabIndex<HTMLTableSectionElement>(navigableCount);
  const [, navigate] = useLocation();

  return (
    <TableBody ref={containerRef} onKeyDown={onContainerKeyDown}>
      {rows.map((row, i) => {
        const href = hrefs[i];
        const rovingIndex = rovingIndices[i];
        return (
          <ExecutionRow
            key={row.id}
            row={row}
            kind={kind}
            href={href}
            tabIndex={rovingIndex === null ? undefined : getTabIndex(rovingIndex)}
            // ExecutionRow only invokes these for rows with an href, so the null checks below
            // narrow types rather than guard a reachable branch.
            onSelect={() => {
              if (rovingIndex !== null) {
                setActiveIndex(rovingIndex);
              }
            }}
            onOpenDetail={() => {
              if (href) {
                navigate(href);
              }
            }}
          />
        );
      })}
    </TableBody>
  );
}

export function ExecutionTable({
  records,
  kind,
  tableId,
  appKey,
  handlerKind,
  handlerId,
  instanceQs,
}: ExecutionTableProps) {
  const [showAll, setShowAll] = useState(false);
  const visible = showAll ? records : records.slice(0, INITIAL_ROWS);

  const table = useTable({
    features,
    data: visible,
    columns,
    getRowId: (record, index) => record.execution_id ?? `${kind}-${index}`,
  });

  if (records.length === 0) {
    return <ExecutionEmptyState kind={kind} />;
  }

  return (
    <>
      <Table
        className="table-fixed bg-card max-mobile:table-auto [&_td]:overflow-hidden [&_td]:text-ellipsis"
        data-testid={tableId}
      >
        <ExecutionTableHead table={table} />
        <ExecutionRows
          table={table}
          kind={kind}
          appKey={appKey}
          handlerKind={handlerKind}
          handlerId={handlerId}
          instanceQs={instanceQs}
        />
      </Table>
      {records.length > INITIAL_ROWS && (
        <ShowMoreButton showAll={showAll} onToggle={() => setShowAll((prev) => !prev)} totalCount={records.length} />
      )}
    </>
  );
}
