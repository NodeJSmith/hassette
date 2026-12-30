import { useEffect } from "react";
import { useLocation } from "wouter";

import { cn } from "@/lib/utils";

import { useBreadcrumbs } from "../../hooks/use-breadcrumbs";
import { useQueryParams } from "../../hooks/use-query-params";
import { isTimePreset, useAppStore } from "../../state/store";
import { usesTimeRange } from "../../utils/app-routes";
import { SHORTCUT_HINT } from "../../utils/keyboard";
import { Breadcrumbs } from "../shared/breadcrumbs";
import { TimePresetSelector } from "./time-preset-selector";

interface TopBarProps {
  onOpenJump: () => void;
  /** Receives the element a page's `BackLink` renders into. */
  slotRef: (element: HTMLElement | null) => void;
}

/** Applies a `?window=` link's time range. It lives here because the bar is mounted on every page. */
function useWindowParam(): void {
  const setUrlWindowParam = useAppStore((s) => s.setUrlWindowParam);
  const qp = useQueryParams();

  useEffect(() => {
    const windowParam = qp.get("window");
    setUrlWindowParam(windowParam !== null && isTimePreset(windowParam) ? windowParam : null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mount-only; qp/setUrlWindowParam are stable
  }, []);
}

/** The bar above every page: the way back, the time range, and "Jump to". A phone has "Jump to" in its header. */
export function TopBar({ onOpenJump, slotRef }: TopBarProps) {
  const [location] = useLocation();
  const crumbs = useBreadcrumbs();
  const showRange = usesTimeRange(location);
  useWindowParam();

  return (
    <div
      className={cn(
        "sticky top-0 z-[var(--z-top-bar-layer)] flex min-h-[58px] w-full max-w-[1140px] shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b border-[var(--look-line-page)] bg-inherit px-9 py-2.5 max-sidebar:static max-mobile:px-3.5",
        // A phone keeps "Jump to" in its header, so without a time range or a link (a way back, or a crumb) the bar
        // would be empty there.
        !showRange && "max-sidebar:[&:not(:has(a))]:hidden",
      )}
      data-testid="top-bar"
    >
      <div className="peer flex items-center gap-3 empty:hidden" ref={slotRef} />
      {/* A single crumb only repeats the page's name. A page's own link back replaces the whole trail. */}
      {crumbs.length > 1 && (
        <div className="min-w-0 peer-[:not(:empty)]:hidden">
          <Breadcrumbs items={crumbs} />
        </div>
      )}
      <div className="ml-auto flex items-center gap-3">
        {showRange && <TimePresetSelector />}
        <button
          type="button"
          className="flex min-h-[39px] cursor-pointer items-center gap-3.5 rounded-[9px] border border-[var(--look-edge)] bg-[var(--look-panel)] px-3 py-[5px] [font-family:inherit] text-sm whitespace-nowrap text-[var(--look-ink-dim)] shadow-[var(--look-raise-small)] hover:bg-[var(--look-hover)] max-sidebar:hidden"
          data-testid="jump-to"
          onClick={onOpenJump}
        >
          Jump to
          <kbd className="rounded-[5px] border border-[var(--look-edge)] px-1.5 py-px text-xs">{SHORTCUT_HINT}</kbd>
        </button>
      </div>
    </div>
  );
}
