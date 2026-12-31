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
};

/**
 * The colored icon that says what started the run a row is about: an event, a button press or a start by hand, a clock
 * time or delay, a repeating interval. `warn` replaces it on a refused call. Decorative: the row's text says the same.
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
