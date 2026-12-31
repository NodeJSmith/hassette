/** What happened to Hassette itself, one entry per thing, newest first. */

import type { DiagnosticsHistory, Freeze } from "@/api/endpoints";
import { clockTime } from "@/utils/day-time";
import { nameList } from "@/utils/format";
import { type HassettePart, ifBroken } from "@/utils/hassette-parts";
import { MISSED } from "@/utils/outage";
import { fileName } from "@/utils/setting-value";

import { type CounterRow, losses } from "./counters-model";
import { countedText, freezeText, lengthText, spanText } from "./words";

export interface ActivityEntry {
  key: string;
  ts: number;
  /** The part it happened to, or "Hassette" for the whole of it. */
  who: string;
  level: "info" | "warning" | "error";
  /** What happened. A `code` name in it is wrapped in backticks. */
  text: string;
  /** What the reader would have missed. */
  meaning: string;
  /** The error or the stack. */
  detail: string | null;
}

/** A freeze this long is worth listing with restarts and lost connections; shorter ones are only in Details. */
export const LONG_FREEZE_SECONDS = 1;

/** A stretch of lost records at least this long says when it ended. */
const MIN_SPAN_SHOWING_END_SECONDS = 60;

const PREVIOUS_END: Record<string, string> = {
  clean: "Stopped normally.",
  fatal: "Stopped because of a fatal error.",
  unclean: "Didn’t shut down cleanly.",
};

function restartEntries(restarts: DiagnosticsHistory["restarts"]): ActivityEntry[] {
  return restarts.map((restart) => {
    const down = restart.down_seconds;
    const length = down === null || down === undefined ? null : spanText(restart.ts - down, restart.ts);
    const missed = length
      ? `${MISSED.hassetteDown} during that time.`
      : `${MISSED.hassetteDown} while Hassette was down.`;
    return {
      key: `restart-${restart.session_id}`,
      ts: restart.ts,
      who: "Hassette",
      level: restart.previous_end === "fatal" || restart.previous_end === "unclean" ? "warning" : "info",
      text: length ? `Restarted, and was down for ${length}` : "Restarted",
      meaning: [missed, PREVIOUS_END[restart.previous_end ?? ""]].filter(Boolean).join(" "),
      detail: null,
    };
  });
}

function outageEntries(outages: DiagnosticsHistory["outages"]): ActivityEntry[] {
  return outages.map((outage) => {
    const { started_ts: from, duration_seconds: seconds } = outage;
    // One still going has no end yet, and its length runs up to now.
    const length = typeof seconds === "number" ? spanText(from, outage.ended_ts ?? from + seconds) : null;
    let text = length ? `Lost the connection for ${length}` : "Lost the connection";
    let meaning = length
      ? `${MISSED.homeAssistantLost} during that time.`
      : `${MISSED.homeAssistantLost} during that time. How long that was wasn’t recorded.`;
    if (outage.ending === "still_down") {
      text = "Lost the connection, and it isn’t back yet";
      meaning = "Handlers haven’t seen anything that changed in Home Assistant since then.";
    } else if (outage.ending === "hassette_stopped" && length) {
      text = `Lost the connection for ${length}, until Hassette stopped`;
    }
    return {
      key: `outage-${outage.started_ts}`,
      ts: outage.started_ts,
      who: "Home Assistant" satisfies HassettePart,
      level: outage.ending === "still_down" ? "error" : "warning",
      text,
      meaning,
      detail: outage.cause ?? null,
    };
  });
}

function failureEntries(
  failures: DiagnosticsHistory["service_failures"],
  partOf: (service: string) => HassettePart | undefined,
): ActivityEntry[] {
  return failures.map((failure) => {
    const part = partOf(failure.service);
    const name = `\`${failure.service}\``;
    let text = `${name} failed, and didn’t run for ${lengthText(failure.duration_seconds)}`;
    if (failure.ending === "still_down") text = `${name} failed, and isn’t running`;
    if (failure.ending === "hassette_stopped") text = `${name} failed, and didn’t run again before Hassette stopped`;
    return {
      key: `service-${failure.service}-${failure.started_ts}`,
      ts: failure.started_ts,
      who: part ?? "Hassette",
      level: "error",
      text,
      meaning: ifBroken(failure.service, part),
      detail: [failure.exception_type, failure.error].filter(Boolean).join(": ") || null,
    };
  });
}

export function stackText(freeze: Freeze): string | null {
  return freeze.stack.map((frame) => `${frame.filename}:${frame.lineno} in ${frame.function}`).join("\n") || null;
}

/** Whose code a freeze was in: the app that caused it, else the file its stack ends in. */
export function freezeCause(freeze: Freeze, appName: (appKey: string) => string): string | null {
  if (freeze.app_key) return appName(freeze.app_key);
  const file = freeze.stack[0]?.filename;
  return file ? fileName(file) : null;
}

export function freezeEntry(freeze: Freeze, appName: (appKey: string) => string): ActivityEntry {
  let cause = "No app was found to have caused it.";
  if (freeze.app_key) {
    const handler = freeze.handler ? ` in \`${freeze.handler.handler_method}\`` : "";
    cause = `${appName(freeze.app_key)} caused it${handler}.`;
  } else if (freeze.reason === "displaced") {
    cause = "An app was running then, but wasn’t the cause.";
  }
  const length = typeof freeze.duration_seconds === "number" ? ` for ${freezeText(freeze.duration_seconds)}` : "";
  return {
    key: `freeze-${freeze.ts}`,
    ts: freeze.ts,
    who: freeze.app_key ? appName(freeze.app_key) : "Hassette",
    level: "info",
    text: `Froze${length}`,
    meaning: `Events and jobs had to wait until this code finished, then ran as normal. ${cause}`,
    detail: stackText(freeze),
  };
}

function lossEntries(counters: CounterRow[]): ActivityEntry[] {
  return losses(counters).map((loss) => {
    const parts = [...new Set(loss.rows.map((row) => row.part))];
    const counted = nameList(loss.rows.map((row) => countedText(row.name, row.count)));
    const until = loss.lastTs - loss.firstTs >= MIN_SPAN_SHOWING_END_SECONDS ? `, until ${clockTime(loss.lastTs)}` : "";
    return {
      key: `loss-${loss.firstTs}`,
      ts: loss.firstTs,
      who: parts.length === 1 ? parts[0] : ("History" satisfies HassettePart),
      level: "warning",
      text: `${counted}${until}`,
      meaning: [...new Set(loss.rows.map((row) => row.meaning))].join(" "),
      detail: null,
    };
  });
}

interface ActivityInput {
  history: DiagnosticsHistory | undefined;
  counters: CounterRow[];
  partOf: (service: string) => HassettePart | undefined;
  appName: (appKey: string) => string;
}

export function activityEntries({ history, counters, partOf, appName }: ActivityInput): ActivityEntry[] {
  const long = (history?.freezes ?? []).filter((freeze) => (freeze.duration_seconds ?? 0) >= LONG_FREEZE_SECONDS);
  return [
    ...restartEntries(history?.restarts ?? []),
    ...outageEntries(history?.outages ?? []),
    ...failureEntries(history?.service_failures ?? [], partOf),
    ...long.map((freeze) => freezeEntry(freeze, appName)),
    ...lossEntries(counters),
  ].sort((a, b) => b.ts - a.ts);
}
