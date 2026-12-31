import { keepPreviousData } from "@tanstack/react-query";
import { Link } from "wouter";

import { getDiagnosticsHistory } from "@/api/endpoints";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { DIAGNOSTICS_PATH } from "@/utils/app-routes";
import { latestOutage, outageText } from "@/utils/outage";

/** The latest time in the range that Hassette was down, since no app could run then and no row shows it. */
export function AppsOutage({ nowMs }: { nowMs: number }) {
  const urlWindowParam = useAppStore((s) => s.urlWindowParam);
  // An error is left to Diagnostics, which reads the same history and says what couldn't be read.
  const { data: history } = useScopedQuery(
    queryKeys.restarts(),
    (since, signal) => getDiagnosticsHistory(since, signal),
    { placeholderData: keepPreviousData },
  );
  const outage = latestOutage(history?.restarts ?? []);
  if (!outage) return null;

  const href = urlWindowParam ? `${DIAGNOSTICS_PATH}?window=${urlWindowParam}` : DIAGNOSTICS_PATH;
  return (
    <div
      className="mb-[22px] flex flex-wrap items-baseline justify-between gap-x-5 gap-y-1 rounded-2xl bg-[var(--look-head-warn)] px-5 py-3.5 shadow-[inset_0_0_0_1px_var(--look-head-warn-edge)]"
      data-testid="apps-outage"
    >
      <p className="m-0">
        <b className="font-semibold">Hassette was {outageText(outage, nowMs)}.</b> Handlers and jobs didn’t run.
      </p>
      <Link href={href} className={TEXT_LINK_CLASS}>
        See details
      </Link>
    </div>
  );
}
