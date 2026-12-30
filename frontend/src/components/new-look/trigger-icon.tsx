import { CircleDot, Clock, Ellipsis, type LucideIcon, RotateCw, TriangleAlert, Zap } from "lucide-react";

import { cn } from "@/lib/utils";
import type { IconKind } from "@/utils/run-description";

const ICONS: Record<IconKind, { Icon: LucideIcon; tone: string }> = {
  event: { Icon: Zap, tone: "bg-[var(--look-icon-event-bg)] text-[var(--look-icon-event)]" },
  press: { Icon: CircleDot, tone: "bg-[var(--look-icon-press-bg)] text-[var(--look-icon-press)]" },
  clock: { Icon: Clock, tone: "bg-[var(--look-icon-clock-bg)] text-[var(--look-icon-clock)]" },
  timer: { Icon: RotateCw, tone: "bg-[var(--look-icon-timer-bg)] text-[var(--look-icon-timer)]" },
  none: { Icon: Ellipsis, tone: "bg-[var(--look-icon-none-bg)] text-[var(--look-icon-none)]" },
  warn: { Icon: TriangleAlert, tone: "bg-[var(--look-icon-warn-bg)] text-[var(--look-icon-warn)]" },
  bad: { Icon: TriangleAlert, tone: "bg-[var(--look-icon-bad-bg)] text-[var(--look-icon-bad)]" },
};

/**
 * The colored icon that says what starts a handler, job or app row: an event, a button press or a start by hand, a
 * clock time or delay, a repeating interval. `warn` and `bad` replace it on a row with a problem. Decorative: the
 * row's text says the same.
 */
export function TriggerIcon({ kind }: { kind: IconKind }) {
  const { Icon, tone } = ICONS[kind];
  return (
    <span
      className={cn("grid size-[34px] place-items-center rounded-[10px]", tone)}
      data-icon={kind}
      aria-hidden="true"
    >
      <Icon size={20} strokeWidth={1.9} />
    </span>
  );
}
