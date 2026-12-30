import { cn } from "@/lib/utils";

import { useQueryParams } from "../../hooks/use-query-params";
import type { TimePreset } from "../../state/store";
import { useAppStore } from "../../state/store";

const PRESETS: { value: TimePreset; label: string }[] = [
  { value: "since-restart", label: "Since restart" },
  { value: "1h", label: "1h" },
  { value: "24h", label: "24h" },
  { value: "7d", label: "7d" },
];

export function TimePresetSelector() {
  const timePreset = useAppStore((s) => s.timePreset);
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  const setTimePreset = useAppStore((s) => s.setTimePreset);
  const setUrlWindowParam = useAppStore((s) => s.setUrlWindowParam);
  const qp = useQueryParams();

  const current = urlWindowParam ?? timePreset;

  const handlePreset = (value: TimePreset) => {
    setTimePreset(value);
    setUrlWindowParam(value);
    qp.set({ window: value });
  };

  return (
    <div
      className="flex rounded-[9px] border border-[var(--look-edge)] bg-[var(--look-panel)] p-[3px] text-sm shadow-[var(--look-raise-small)]"
      role="group"
      aria-label="Time range"
      data-testid="time-preset-selector"
    >
      {PRESETS.map(({ value, label }) => {
        const active = current === value;
        return (
          <button
            key={value}
            type="button"
            className={cn(
              "cursor-pointer rounded-md border-0 bg-transparent px-3 py-[5px] [font-family:inherit] whitespace-nowrap text-[var(--look-ink-dim)] max-sidebar:min-h-9 max-small-mobile:px-2.5",
              !active && "hover:bg-[var(--look-hover)]",
              active && "bg-[var(--look-accent-bg)] font-semibold text-[var(--look-accent)]",
            )}
            aria-pressed={active}
            onClick={() => handlePreset(value)}
          >
            {label}
          </button>
        );
      })}
    </div>
  );
}
