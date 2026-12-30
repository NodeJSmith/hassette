import { Link } from "wouter";

import { OpenRow } from "@/components/new-look/open-row";
import { TEXT_LINK_CLASS } from "@/components/new-look/text-link";
import { cn } from "@/lib/utils";

import { Dot } from "./dot";
import type { PartHealth } from "./health-model";

const STATUS_CLASS = {
  good: "text-[var(--look-good)]",
  warn: "text-[var(--look-warn)]",
  bad: "text-[var(--look-bad)]",
};

interface PartRowProps {
  health: PartHealth;
  open: boolean;
  onToggle: () => void;
  /** Where its counters are listed, when it has any. */
  countersHref: string | null;
}

/** One part of Hassette. It opens to any error and the services in it. */
export function PartRow({ health, open, onToggle, countersHref }: PartRowProps) {
  return (
    <OpenRow
      open={open}
      onToggle={onToggle}
      testId={`diag-part-${health.part}`}
      className="grid-cols-[10px_minmax(0,1fr)_auto] gap-x-3.5 px-2 py-[9px]"
      summary={
        <>
          <Dot tone={health.level} className="mt-2" />
          <span className="min-w-0">
            <span className="block text-[17px] font-semibold">{health.part}</span>
            <span className="block text-pretty text-[var(--look-ink-dim)]">{health.text}</span>
          </span>
          <span className={cn("max-w-[14ch] text-end text-[15px]", STATUS_CLASS[health.level])}>{health.status}</span>
        </>
      }
    >
      <div className="ps-8 pe-2 pb-3.5 text-[15px]">
        {health.error && (
          <pre className="mt-1 mb-2.5 overflow-x-auto rounded-lg bg-[var(--look-page)] px-3.5 py-3 font-[family-name:var(--font-mono)] text-[13px] leading-[1.55] whitespace-pre-wrap">
            {health.error}
          </pre>
        )}
        <ul className="m-0 grid list-none grid-cols-[repeat(auto-fill,minmax(230px,1fr))] gap-x-4 gap-y-0.5 p-0">
          {health.services.map((service) => (
            <li key={service.name} className="flex min-w-0 items-center gap-2.5">
              <Dot tone={service.level} />
              <code className="!bg-transparent !p-0">{service.name}</code>
              {service.level !== "good" && (
                <span className="text-[var(--look-ink-dim)]">
                  {service.level === "bad" ? "not running" : "not ready"}
                </span>
              )}
            </li>
          ))}
        </ul>
        {countersHref && (
          <p className="mt-2.5 mb-0">
            <Link href={countersHref} className={TEXT_LINK_CLASS}>
              See its counters
            </Link>
          </p>
        )}
      </div>
    </OpenRow>
  );
}
