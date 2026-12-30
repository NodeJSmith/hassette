import { TracebackLines } from "@/components/shared/traceback-viewer";
import { cn } from "@/lib/utils";

/** A traceback on a redesigned page. */
export function Traceback({ text, className }: { text: string; className?: string }) {
  return (
    <pre
      className={cn(
        "my-1.5 block overflow-x-auto rounded-lg bg-[var(--look-page)] px-3.5 py-3 font-mono text-[13px] leading-[1.55] whitespace-pre-wrap",
        className,
      )}
    >
      <TracebackLines traceback={text} />
    </pre>
  );
}
