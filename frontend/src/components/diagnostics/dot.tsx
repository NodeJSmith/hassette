import { cn } from "@/lib/utils";

export type DotTone = "good" | "warn" | "bad" | "idle" | "none";

const DOT_CLASS: Record<DotTone, string> = {
  good: "bg-[var(--look-good-dot)]",
  warn: "bg-[var(--look-warn-dot)]",
  bad: "bg-[var(--look-bad-dot)]",
  idle: "bg-[var(--look-idle-dot)]",
  none: "",
};

/** How something is doing. Always beside a word that says the same. */
export function Dot({ tone, className }: { tone: DotTone; className?: string }) {
  return (
    <span
      className={cn("inline-block size-2.5 shrink-0 rounded-full", DOT_CLASS[tone], className)}
      aria-hidden="true"
    />
  );
}
