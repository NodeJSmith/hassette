import { keepPreviousData } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";
import { Link } from "wouter";

import { getDiagnosticsHistory } from "@/api/endpoints";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { DIAGNOSTICS_PATH } from "@/utils/app-routes";
import { getStoredValue, setStoredValue } from "@/utils/local-storage";
import { latestOutage, MISSED, outageText, STILL_LOST_REFETCH_MS } from "@/utils/outage";

import { TEXT_LINK_CLASS } from "./text-link";

const HIDDEN_KEY = "hiddenOutageEnd";
const isNumber = (value: unknown): value is number => typeof value === "number";

/**
 * The latest time in the range that Hassette was down or had lost Home Assistant, which no app's row can show. Hiding
 * it lasts in this browser until a later one ends.
 */
export function OutageStrip({ nowMs }: { nowMs: number }) {
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  // An error is left to Diagnostics, which reads the same history and says what couldn't be read.
  const { data: history } = useScopedQuery(
    queryKeys.outages(),
    (since, signal) => getDiagnosticsHistory(since, signal),
    {
      placeholderData: keepPreviousData,
      refetchInterval: ({ state }) =>
        state.data?.outages.some(({ ending }) => ending === "still_down") ? STILL_LOST_REFETCH_MS : false,
    },
  );
  const [hiddenEnd, setHiddenEnd] = useState(() => getStoredValue(HIDDEN_KEY, 0, isNumber));
  const outage = history && latestOutage(history, nowMs);
  // An earlier one doesn't take the place of the one that was hidden.
  if (!outage || outage.to <= hiddenEnd) return null;
  const { to } = outage;

  function hide() {
    setStoredValue(HIDDEN_KEY, to);
    setHiddenEnd(to);
  }

  const href = urlWindowParam ? `${DIAGNOSTICS_PATH}?window=${urlWindowParam}` : DIAGNOSTICS_PATH;
  return (
    <div
      className="mb-[22px] flex items-start justify-between gap-x-4 rounded-2xl bg-[var(--look-head-warn)] px-5 py-3.5 shadow-[inset_0_0_0_1px_var(--look-head-warn-edge)]"
      data-testid="outage"
    >
      <div className="flex min-w-0 grow flex-wrap items-baseline justify-between gap-x-5 gap-y-1">
        <p className="m-0">
          <b className="font-semibold">Hassette {outageText(outage, nowMs)}.</b> {MISSED[outage.what]}.
        </p>
        <Link href={href} className={TEXT_LINK_CLASS}>
          See details
        </Link>
      </div>
      <button
        type="button"
        onClick={hide}
        aria-label="Hide"
        title="Hide"
        className="-my-1 grid size-8 shrink-0 cursor-pointer place-items-center rounded-lg text-[var(--look-ink-dim)] hover:text-[var(--look-ink)]"
        data-testid="outage-hide"
      >
        <X size={18} aria-hidden="true" />
      </button>
    </div>
  );
}
