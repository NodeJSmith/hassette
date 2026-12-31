/** Whether each part of Hassette is working, and the headline that says so. */

import type { DiagnosticsHistory, ResourceStatus } from "@/api/endpoints";
import type { HeadlineTone } from "@/components/new-look/headline";
import type { ConnectionStatus } from "@/state/store";
import { clockTime } from "@/utils/day-time";
import { nameList } from "@/utils/format";
import { DIAGNOSTICS_PARTS, type HassettePart, ifBroken } from "@/utils/hassette-parts";

import type { CounterRow } from "./counters-model";
import { countedText, timesText } from "./words";

export interface Service {
  name: string;
  part: HassettePart;
  status: ResourceStatus;
  error: string | null;
  /** What the service last said about itself, such as why it can't connect. */
  reason: string | null;
}

export type Level = "good" | "warn" | "bad";

export interface PartHealth {
  part: HassettePart;
  level: Level;
  /** The word or two at the end of the row. */
  status: string;
  /** The line under the part's name. */
  text: string;
  /** What it means for apps, for the headline when this part is the problem. */
  consequence: string;
  error: string | null;
  services: { name: string; level: Level }[];
}

export interface HealthInput {
  services: Service[];
  /** Null until Hassette has said. */
  homeAssistantConnected: boolean | null;
  /** True until Hassette has connected to Home Assistant for the first time. */
  starting: boolean;
  /** False while apps are still being held back, until Home Assistant's states have been read. */
  appsReleased: boolean;
  logPersistenceActive: boolean;
  /** The database can't be read, whatever the service's own status says. */
  historyUnreadable: boolean;
  /** When the outage that is still going began. */
  disconnectedSince: number | null;
  /** When the latest one ended. */
  connectedSince: number | null;
  counters: CounterRow[];
  /** The time range, as a sentence says it. */
  range: string;
}

/** How many restarts a response lists at most (`MAX_QUERY_LIMIT` in the server), so a full list may leave some out. */
const RESTARTS_LISTED = 500;
const BROKEN: ReadonlySet<ResourceStatus> = new Set(["failed", "crashed", "stopped"]);
const STATUS_WORD: Partial<Record<ResourceStatus, string>> = {
  failed: "Failed",
  crashed: "Failed",
  stopped: "Stopped",
  starting: "Starting",
  not_started: "Not started",
  stopping: "Stopping",
};

/** The service's reason when it has nothing to add to "not connected": `NOT_CONNECTED_REASON` in the server. */
const PLAIN_DISCONNECT = "Not connected to Home Assistant";
const HISTORY_UNREADABLE =
  "The database can’t be read, so past runs can’t be shown and new ones may not be saved. Apps keep running.";
/** Nothing restarts a failed service while Hassette runs. */
const RESTART_HINT = "Restarting Hassette starts it again.";

function serviceLevel(status: ResourceStatus): Level {
  if (status === "running") return "good";
  return BROKEN.has(status) ? "bad" : "warn";
}

function partHealth(part: HassettePart, does: string, input: HealthInput): PartHealth {
  const own = input.services.filter((service) => service.part === part);
  const services = own.map((service) => ({ name: service.name, level: serviceLevel(service.status) }));
  const failed = own.find((service) => BROKEN.has(service.status));
  const health = (
    level: Level,
    status: string,
    text: string,
    { error = null, consequence = text }: { error?: string | null; consequence?: string } = {},
  ): PartHealth => ({ part, level, status, text, consequence, error, services });

  if (part === "Home Assistant" && input.homeAssistantConnected === false) {
    // A rejected token, or a Home Assistant that's still starting, is only said here.
    const said = own.find((service) => service.name === "WebsocketService")?.reason ?? null;
    const why = failed?.error ?? (said === PLAIN_DISCONNECT ? null : said);
    if (input.starting) return health("bad", "Not connected", "Hassette hasn’t connected yet.", { error: why });
    const since = input.disconnectedSince;
    const text = since
      ? `Disconnected since ${clockTime(since)}. Entity states are from then.`
      : "Disconnected. Entity states are out of date.";
    return health("bad", "Not connected", text, { error: why });
  }
  if (part === "History" && input.historyUnreadable) {
    const details = { error: failed?.error ?? null, consequence: HISTORY_UNREADABLE };
    return health("bad", "Can’t be read", "The database can’t be read.", details);
  }
  if (failed) {
    const consequence = ifBroken(failed.name, part);
    const text = `${failed.name} isn’t running. ${RESTART_HINT}`;
    return health("bad", STATUS_WORD[failed.status] ?? "Failed", text, { error: failed.error, consequence });
  }
  if (part === "Logs" && !input.logPersistenceActive) {
    return health("warn", "Not saving", "Log lines aren’t being saved.");
  }
  const busy = own.find((service) => service.status !== "running");
  if (busy) return health("warn", STATUS_WORD[busy.status] ?? busy.status, does, { error: busy.error });

  const lost = input.counters.filter((row) => row.part === part && row.kind === "loss" && row.count > 0);
  if (lost.length > 0) {
    const counted = lost.map((row) => countedText(row.name, row.count));
    return health("warn", "Records lost", `${nameList(counted)} ${input.range}.`);
  }

  const since = part === "Home Assistant" ? input.connectedSince : null;
  return health("good", "Working", since ? `Connected since ${clockTime(since)}.` : does);
}

export function partsHealth(input: HealthInput): PartHealth[] {
  return DIAGNOSTICS_PARTS.map(({ name, diagnostics }) => partHealth(name, diagnostics.does, input));
}

export interface DiagnosticsHeadline {
  tone: HeadlineTone;
  title: string;
  detail: string;
}

/** "Lost Home Assistant twice and restarted once in the last 24 hours." */
export function calmDetail(history: DiagnosticsHistory, range: string, sinceRestart: boolean): string {
  const lost = history.outages.length;
  // The restart that began this run of Hassette isn't something that happened since it.
  const restarts = sinceRestart ? 0 : history.restarts.length;
  const restarted = `restarted ${restarts >= RESTARTS_LISTED ? "at least " : ""}${timesText(restarts)}`;
  const said = nameList(
    [lost ? `lost Home Assistant ${timesText(lost)}` : "", restarts ? restarted : ""].filter(Boolean),
  );
  if (said) return `${said[0].toUpperCase()}${said.slice(1)} ${range}.`;
  return `No ${sinceRestart ? "" : "restarts or "}lost connections ${range}.`;
}

export interface HeadlineInput extends HealthInput {
  connection: ConnectionStatus;
  /** Set when Hassette's status couldn't be fetched at all. */
  statusError: string | null;
  /** The calm sentence about the range, when the history could be read. */
  calm: string;
  /**
   * When Hassette was down, or had lost Home Assistant, for a while in the range: "was down from 3:28 AM to 1:59 PM",
   * and what apps missed.
   */
  outage: { text: string; missed: string } | null;
}

/**
 * What's worst, in one short sentence. Red is for a part that isn't working now, amber for one that isn't ready yet,
 * for history that was lost, and for a while when Hassette was down or had lost Home Assistant. A counted failure,
 * such as an app's error handler failing, is neither: only lost records turn a part amber, and Details shows the rest.
 */
export function headlineFor(input: HeadlineInput, parts: PartHealth[]): DiagnosticsHeadline {
  if (input.connection !== "connected" && input.connection !== "connecting") {
    return {
      tone: "bad",
      title: "Can’t reach Hassette.",
      detail: "What’s below is from before the connection was lost.",
    };
  }
  if (input.statusError !== null) {
    return { tone: "bad", title: "Can’t read Hassette’s status.", detail: input.statusError };
  }

  const broken = parts.filter((part) => part.level === "bad");
  if (broken.length > 0) {
    const [first, ...others] = broken;
    const also = others.length
      ? ` ${nameList(others.map((part) => part.part))} ${others.length === 1 ? "isn’t" : "aren’t"} working either.`
      : "";
    if (first.part === "Home Assistant" && input.homeAssistantConnected === false) {
      const dropped = input.disconnectedSince
        ? `The connection dropped at ${clockTime(input.disconnectedSince)}. `
        : "";
      const detail = input.starting
        ? "Apps start once it connects."
        : `${dropped}Until it’s back, handlers don’t see changes and calls to Home Assistant fail. Scheduled jobs still run.`;
      const title = input.starting ? "Waiting for Home Assistant." : "Can’t reach Home Assistant.";
      return { tone: "bad", title, detail: detail + also };
    }
    if (first.part === "History" && input.historyUnreadable) {
      return { tone: "bad", title: "Hassette can’t read its history.", detail: first.consequence + also };
    }
    return { tone: "bad", title: `${first.part} isn’t fully working.`, detail: first.consequence + also };
  }

  if (input.starting) {
    return { tone: "warn", title: "Hassette is still starting.", detail: "Some parts aren’t ready yet." };
  }
  if (!input.appsReleased) {
    const detail = "Hassette is still reading Home Assistant’s states, and apps start once it has.";
    return { tone: "warn", title: "Apps haven’t started yet.", detail };
  }
  if (!input.logPersistenceActive) {
    return { tone: "warn", title: "Log lines aren’t being saved.", detail: input.calm };
  }
  const lost = input.counters.filter((row) => row.kind === "loss" && row.count > 0);
  if (lost.length > 0) {
    const counted = nameList(lost.map((row) => countedText(row.name, row.count)));
    // The sentence about the range names it, so the counts only do when there's no such sentence.
    const detail = input.calm ? `${counted}. ${input.calm}` : `${counted} ${input.range}.`;
    return { tone: "warn", title: "Some history is missing.", detail };
  }
  const unready = parts.find((part) => part.level === "warn");
  if (unready) return { tone: "warn", title: `${unready.part} isn’t ready.`, detail: input.calm };
  if (input.outage) {
    const detail = `${input.outage.missed} during that time. ${input.calm}`.trim();
    return { tone: "warn", title: `Hassette is working, but ${input.outage.text}.`, detail };
  }
  return { tone: "good", title: "Hassette is working normally.", detail: input.calm };
}
