import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useLocation } from "wouter";

import { getAllJobs, getAllListeners, getCalledTargets } from "@/api/endpoints";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Command, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useDebounced } from "@/hooks/use-debounced";
import { useManifests } from "@/hooks/use-manifests";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { ALL_TIME_TEXT, NO_MATCHING_CALLS, RANGE_TEXT } from "@/utils/time-window";

import { jumpGroups, type JumpItem } from "./jump-items";

/** Registrations change rarely, so reopening within this long doesn't ask again. */
const REGISTRATIONS_STALE_TIME_MS = 300_000;

interface JumpToProps {
  open: boolean;
  onClose: () => void;
  /** Where focus goes after a pick changes the page. */
  mainContentId: string;
}

/** "Jump to": apps, handlers, jobs, called entities, pages and actions, from one search. */
export function JumpTo({ open, onClose, mainContentId }: JumpToProps) {
  // Nothing triggers this dialog as far as Radix knows, so where focus goes back to is kept here.
  const opener = useRef<Element | null>(null);
  const [location] = useLocation();
  const openedAt = useRef(location);
  // A pick that asks first. Held here because "Jump to" closes, and takes its search with it, before asking.
  const [asking, setAsking] = useState<JumpItem | null>(null);

  const returnFocus = (event: Event) => {
    event.preventDefault();
    const moved = location !== openedAt.current;
    const target = moved ? document.getElementById(mainContentId) : opener.current;
    if (target instanceof HTMLElement) target.focus();
  };

  return (
    <>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          if (!next) onClose();
        }}
      >
        <DialogContent
          showCloseButton={false}
          overlayClassName="z-[var(--z-jump-backdrop)]"
          className="top-6 z-[var(--z-jump-layer)] max-w-[min(var(--size-jump),calc(100%-28px))] translate-y-0 gap-0 rounded-[14px] border-[var(--look-edge)] bg-[var(--look-panel)] p-3 sm:max-w-[min(var(--size-jump),calc(100%-28px))]"
          data-look="new"
          data-testid="jump-dialog"
          onOpenAutoFocus={() => {
            opener.current = document.activeElement;
            openedAt.current = location;
          }}
          onCloseAutoFocus={returnFocus}
        >
          <DialogTitle className="sr-only">Jump to</DialogTitle>
          <DialogDescription className="sr-only">Find an app, handler, job, entity, page or action</DialogDescription>
          {/* Mounted only while open, so it starts blank and fetches nothing until then. */}
          <JumpSearch onClose={onClose} onAsk={setAsking} />
        </DialogContent>
      </Dialog>
      <AlertDialog open={asking !== null} onOpenChange={(next) => !next && setAsking(null)}>
        <AlertDialogContent onCloseAutoFocus={returnFocus}>
          <AlertDialogHeader>
            <AlertDialogTitle>{asking?.confirm?.title}</AlertDialogTitle>
            <AlertDialogDescription>{asking?.confirm?.body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              data-testid="confirm-jump-action"
              onClick={() => {
                asking?.run();
                setAsking(null);
              }}
            >
              {asking?.confirm?.label}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function JumpSearch({ onClose, onAsk }: { onClose: () => void; onAsk: (item: JumpItem) => void }) {
  const [, navigate] = useLocation();
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState("");
  const listRef = useRef<HTMLDivElement>(null);
  const search = query.trim();
  const settled = useDebounced(search);

  const { data: manifests = [] } = useManifests();
  const appStatuses = useAppStore((s) => s.appStatus);
  // Until the restart time is known, a search since the restart covers everything recorded.
  const range = useAppStore((s) => {
    const preset = s.urlWindowParam ?? s.timePreset;
    return preset === "since-restart" && s.restartEpochSeconds === null ? ALL_TIME_TEXT : RANGE_TEXT[preset];
  });
  const listeners = useQuery({
    queryKey: queryKeys.listenersForJump(),
    queryFn: ({ signal }) => getAllListeners(undefined, signal),
    staleTime: REGISTRATIONS_STALE_TIME_MS,
  });
  const jobs = useQuery({
    queryKey: queryKeys.jobsForJump(),
    queryFn: ({ signal }) => getAllJobs(undefined, signal),
    staleTime: REGISTRATIONS_STALE_TIME_MS,
  });
  const targets = useScopedQuery(
    queryKeys.calledTargets(settled),
    (since, signal) => getCalledTargets(settled, since, signal),
    { enabled: settled !== "", waitForRestartEpoch: false },
  );

  const groups = jumpGroups({
    query,
    manifests,
    appStatuses,
    listeners: listeners.data ?? [],
    jobs: jobs.data ?? [],
    // Until the search settles, the targets in hand answer an earlier one.
    targets: settled === search ? (targets.data ?? []) : [],
    range,
    navigate,
  });

  // Enter picks the first match, so the pick goes back to it on every keystroke and when matches arrive late. cmdk
  // scrolls to whatever was picked before, which new matches may have pushed far down, so the list is put back at the
  // top a frame later, after cmdk has scrolled.
  const first = groups[0]?.items[0]?.id ?? "";
  useEffect(() => {
    setPicked(first);
    const frame = requestAnimationFrame(() => {
      if (listRef.current) listRef.current.scrollTop = 0;
    });
    return () => cancelAnimationFrame(frame);
  }, [first, search]);

  // Only a search looks through handlers, jobs and entities.
  const loading = search !== "" && (settled !== search || targets.isFetching || listeners.isPending || jobs.isPending);
  const failed = [
    ...(search !== "" && (listeners.isError || jobs.isError) ? ["handlers and jobs"] : []),
    ...(search !== "" && targets.isError ? ["entities"] : []),
  ];

  return (
    <Command
      label="Jump to an app, handler, job, entity or page"
      shouldFilter={false}
      value={picked}
      onValueChange={setPicked}
      className="bg-transparent text-[var(--look-ink)]"
    >
      <CommandInput
        placeholder="Jump to an app, handler or entity"
        value={query}
        onValueChange={setQuery}
        data-testid="jump-input"
      />
      <CommandList ref={listRef} className="mt-1.5 max-h-[min(480px,70dvh)]" data-testid="jump-results">
        {groups.map((group) => (
          <CommandGroup
            key={group.heading}
            heading={group.heading}
            className="[&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:text-sm [&_[cmdk-group-heading]]:font-semibold [&_[cmdk-group-heading]]:text-[var(--look-ink-dim)]"
          >
            {group.items.map((item) => (
              <CommandItem
                key={item.id}
                value={item.id}
                className="min-h-[var(--size-touch)] flex-wrap justify-between gap-x-3 gap-y-0 rounded-lg px-2.5 text-base data-[selected=true]:bg-[var(--look-accent-bg)] data-[selected=true]:text-[var(--look-ink)]"
                data-testid={`jump-result-${item.id}`}
                onSelect={() => {
                  if (item.confirm) onAsk(item);
                  else item.run();
                  onClose();
                }}
              >
                <span className={item.code ? "font-mono text-[0.92em]" : undefined}>{item.label}</span>
                {item.what && <span className="text-[15px] text-[var(--look-ink-dim)]">{item.what}</span>}
              </CommandItem>
            ))}
          </CommandGroup>
        ))}
        {failed.length > 0 && (
          <p className="m-0 px-2.5 py-3 text-[var(--look-ink-dim)]">Couldn't search {failed.join(" or ")}.</p>
        )}
        {groups.length === 0 && !loading && failed.length === 0 && (
          <div className="px-2.5 py-3.5">
            <p className="m-0">Nothing matches “{search}”.</p>
            {/* Everything else is searched whatever the time range. */}
            <p className="mt-1 mb-0 text-[15px] text-[var(--look-ink-dim)]">
              {NO_MATCHING_CALLS} {range}
            </p>
          </div>
        )}
      </CommandList>
    </Command>
  );
}
