import { keepPreviousData } from "@tanstack/react-query";
import { Link } from "wouter";

import { getDiagnosticsHistory } from "@/api/endpoints";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { DIAGNOSTICS_PATH } from "@/utils/app-routes";
import { latestOutage, MISSED, outageText, STILL_LOST_REFETCH_MS } from "@/utils/outage";

import { TEXT_LINK_CLASS } from "./text-link";

/** The latest time in the range that Hassette was down or had lost Home Assistant, which no app's row can show. */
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
  const outage = history && latestOutage(history);
  if (!outage) return null;

  const href = urlWindowParam ? `${DIAGNOSTICS_PATH}?window=${urlWindowParam}` : DIAGNOSTICS_PATH;
  return (
    <div
      className="mb-[22px] flex flex-wrap items-baseline justify-between gap-x-5 gap-y-1 rounded-2xl bg-[var(--look-head-warn)] px-5 py-3.5 shadow-[inset_0_0_0_1px_var(--look-head-warn-edge)]"
      data-testid="outage"
    >
      <p className="m-0">
        <b className="font-semibold">Hassette {outageText(outage, nowMs)}.</b> {MISSED[outage.what]}.
      </p>
      <Link href={href} className={TEXT_LINK_CLASS}>
        See details
      </Link>
    </div>
  );
}
