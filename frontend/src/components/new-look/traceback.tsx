import { TracebackLines } from "@/components/shared/traceback-viewer";
import { cn } from "@/lib/utils";

/** Preformatted text set apart in an opened row: a traceback, a stack or an error. Margins stay with the caller. */
export const CODE_BLOCK_CLASS =
  "overflow-x-auto rounded-lg bg-[var(--look-page)] px-3.5 py-3 font-mono text-[13px] leading-[1.55] whitespace-pre-wrap";

/** A traceback, with its files and line numbers coloured. */
export function Traceback({ text, className }: { text: string; className?: string }) {
  return (
    <pre className={cn(CODE_BLOCK_CLASS, "my-1.5 block", className)}>
      <TracebackLines traceback={text} />
    </pre>
  );
}
