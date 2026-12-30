import type { ReactNode } from "react";

import type { ApiWrite } from "@/api/endpoints";
import { lastDotSegment } from "@/utils/format";
import { calledParts, type EntityName, type Sentence } from "@/utils/run-description";

/** A device or value inside a sentence. */
export function Device({ children }: { children: ReactNode }) {
  return <b className="font-semibold text-[var(--look-ink)]">{children}</b>;
}

/** A problem named in a row's status: red for a failure, amber for a refused call. */
export function Flag({ tone, children }: { tone: "bad" | "warn"; children: ReactNode }) {
  return (
    <span className={tone === "bad" ? "font-semibold text-[var(--look-bad)]" : "font-semibold text-[var(--look-warn)]"}>
      {children}
    </span>
  );
}

/** A sentence's plain, code, device and change pieces, each in its own style. */
export function SentenceText({ sentence }: { sentence: Sentence }) {
  return (
    <>
      {sentence.map((piece, index) => {
        // Pieces never reorder within a sentence, so the index is a stable key.
        const key = index;
        if (typeof piece === "string") return <span key={key}>{piece}</span>;
        if ("code" in piece) return <code key={key}>{piece.code}</code>;
        if ("device" in piece) return <Device key={key}>{piece.device}</Device>;
        return (
          <b key={key} className="font-medium text-[var(--look-ink)]">
            {piece.change}
          </b>
        );
      })}
    </>
  );
}

interface CalledProps {
  calls: readonly ApiWrite[];
  /** The run's total, when the server listed only the first of its calls. */
  callCount?: number;
  name: EntityName;
  /** Capitalizes it, where nothing comes before it. */
  startsLine?: boolean;
}

/** What calls did, naming up to two devices: "called `light.turn_off` on **Stair ceiling**". */
export function Called({ calls, callCount, name, startsLine = false }: CalledProps) {
  const sentence = calledParts(calls, callCount ?? calls.length, name);
  return <SentenceText sentence={startsLine ? capitalized(sentence) : sentence} />;
}

function capitalized([first, ...rest]: Sentence): Sentence {
  return typeof first === "string" ? [first.charAt(0).toUpperCase() + first.slice(1), ...rest] : [first, ...rest];
}

/** The handler or job method that ran, as code. */
export function HandlerName({ method }: { method: string }) {
  return <code>{lastDotSegment(method)}</code>;
}

/** How a call that wasn't accepted ended, in words. */
export function refusalReason({ outcome, error_message: message }: ApiWrite): string {
  if (outcome === "connection_lost") return "No answer, connection lost";
  if (outcome === "unresolved") return "No answer";
  if (outcome === "not_sent") return "Never sent";
  return message ?? "Home Assistant refused it";
}

/** Who made a call that no handler or job is recorded for. A call with a run id has a run: it's still going, its
 *  record was lost, or it's another app's. */
export function unnamedCaller({ execution_id: executionId }: ApiWrite): string {
  return executionId === null ? "A call outside any handler or job" : "A run with no record here";
}
