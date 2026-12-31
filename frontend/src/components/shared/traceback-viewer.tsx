import type { JSX } from "react";

/** `  File "/app/x.py", line 42, in handler` — the only structured line in a traceback. */
const FRAME_RE = /^(\s*)File "(.*)", line (\d+), in (.*)$/;

/**
 * Colour one traceback line by its role.
 *
 * Rendered as JSX rather than injected HTML — traceback text originates in
 * exception messages, so it must never be interpreted as markup.
 */
function renderLine(line: string, key: number): JSX.Element {
  const frame = FRAME_RE.exec(line);
  if (frame) {
    const [, indent, path, lineNo, func] = frame;
    return (
      <span key={key} className="block">
        {indent}
        <span className="text-[var(--look-ink-dim)]">File </span>
        <span className="text-primary" data-traceback-token="path">
          "{path}"
        </span>
        <span className="text-[var(--look-ink-dim)]">, line </span>
        <span className="text-[var(--look-warn)]" data-traceback-token="line-number">
          {lineNo}
        </span>
        <span className="text-[var(--look-ink-dim)]">, in </span>
        <span className="text-[var(--look-traceback-function)]" data-traceback-token="function">
          {func}
        </span>
      </span>
    );
  }

  if (line.startsWith("Traceback")) {
    return (
      <span key={key} className="block text-[var(--look-ink-dim)]">
        {line}
      </span>
    );
  }

  // Everything else is the echoed source line under a frame.
  return (
    <span key={key} className="block text-[var(--look-ink)]">
      {line}
    </span>
  );
}

/** The coloured lines on their own, for callers that supply their own framing. */
export function TracebackLines({ traceback }: { traceback: string }) {
  return <>{traceback.trimEnd().split("\n").map(renderLine)}</>;
}
