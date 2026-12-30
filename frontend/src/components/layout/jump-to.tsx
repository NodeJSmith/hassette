import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useLocation } from "wouter";

import { getAllJobs, getAllListeners, getCalledDevices } from "@/api/endpoints";
import { Command, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useManifests } from "@/hooks/use-manifests";
import { useScopedQuery } from "@/hooks/use-scoped-query";
import { queryKeys } from "@/lib/query-keys";
import { useAppStore } from "@/state/store";
import { RANGE_TEXT } from "@/utils/time-window";

import { jumpGroups } from "./jump-items";

/** Registrations change rarely, so reopening within this long doesn't ask again. */
const REGISTRATIONS_STALE_TIME_MS = 300_000;

/** "Jump to": apps, handlers, jobs, called devices, pages and actions, from one search. */
export function JumpTo({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent
        showCloseButton={false}
        overlayClassName="z-[var(--z-palette-backdrop)]"
        className="top-6 z-[var(--z-palette-layer)] max-w-[min(var(--size-palette),calc(100%-28px))] translate-y-0 gap-0 rounded-[14px] border-[var(--look-edge)] bg-[var(--look-panel)] p-3 sm:max-w-[min(var(--size-palette),calc(100%-28px))]"
        data-look="new"
        data-testid="jump-dialog"
      >
        <DialogTitle className="sr-only">Jump to</DialogTitle>
        <DialogDescription className="sr-only">Find an app, handler, job, device, page or action</DialogDescription>
        {/* Mounted only while open, so it starts blank and fetches nothing until then. */}
        <JumpSearch onClose={onClose} />
      </DialogContent>
    </Dialog>
  );
}

function JumpSearch({ onClose }: { onClose: () => void }) {
  const [, navigate] = useLocation();
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState("");
  const listRef = useRef<HTMLDivElement>(null);
  const search = query.trim();

  const { data: manifests = [] } = useManifests();
  const appStatuses = useAppStore((s) => s.appStatus);
  const preset = useAppStore((s) => s.urlWindowParam ?? s.timePreset);
  const { data: listeners } = useQuery({
    queryKey: queryKeys.allListenersPalette(),
    queryFn: ({ signal }) => getAllListeners(undefined, signal),
    staleTime: REGISTRATIONS_STALE_TIME_MS,
  });
  const { data: jobs } = useQuery({
    queryKey: queryKeys.allJobsPalette(),
    queryFn: ({ signal }) => getAllJobs(undefined, signal),
    staleTime: REGISTRATIONS_STALE_TIME_MS,
  });
  const devices = useScopedQuery(
    queryKeys.calledDevices(search),
    (since, signal) => getCalledDevices(search, since, signal),
    { enabled: search !== "", waitForRestartEpoch: false },
  );

  const groups = jumpGroups({
    query,
    manifests,
    appStatuses,
    listeners: listeners ?? [],
    jobs: jobs ?? [],
    devices: search ? (devices.data ?? []) : [],
    range: RANGE_TEXT[preset],
    navigate,
  });

  // Enter picks the first match, including one that arrives after the typing stopped. The list goes back to the top
  // with it: cmdk scrolls to what was picked before, which new matches may have pushed far down.
  const first = groups[0]?.items[0]?.id ?? "";
  useEffect(() => {
    setPicked(first);
    const frame = requestAnimationFrame(() => {
      if (listRef.current) listRef.current.scrollTop = 0;
    });
    return () => cancelAnimationFrame(frame);
  }, [first, search]);

  const searching = search !== "" && devices.isFetching;

  return (
    <Command
      label="Jump to an app, handler, job, device or page"
      shouldFilter={false}
      value={picked}
      onValueChange={setPicked}
      className="bg-transparent text-[var(--look-ink)]"
    >
      <CommandInput
        placeholder="Jump to an app, handler or device"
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
                  item.run();
                  onClose();
                }}
              >
                <span className={item.code ? "font-mono text-[0.92em]" : undefined}>{item.label}</span>
                {item.what && <span className="text-[15px] text-[var(--look-ink-dim)]">{item.what}</span>}
              </CommandItem>
            ))}
          </CommandGroup>
        ))}
        {devices.isError && search !== "" && (
          <p className="m-0 px-2.5 py-3 text-[var(--look-ink-dim)]">Couldn't search devices.</p>
        )}
        {groups.length === 0 && !searching && !devices.isError && (
          <p className="m-0 px-2.5 py-3.5">Nothing matches “{search}”.</p>
        )}
      </CommandList>
    </Command>
  );
}
