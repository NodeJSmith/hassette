/**
 * Puts a recorded run into words: what triggered it, what it called, and which icon stands for it. Sentences are
 * returned as pieces, because a device, a name from code and plain words are each styled differently.
 */

import type { ApiWrite, AppRun } from "@/api/endpoints";

import { pluralize } from "./format";

/** A piece of a sentence: plain words, a name from code, a device, or the state change that triggered a run. */
export type SentencePiece = string | { code: string } | { device: string } | { change: string };
export type Sentence = SentencePiece[];

/** An entity's friendly name, or its id when it has none. */
export type EntityName = (entityId: string) => string;

export type IconKind = "event" | "press" | "clock" | "timer" | "none" | "warn" | "bad";

/** Entity domains whose change means someone pressed or used something. Their state is only a timestamp. */
export const PRESS_DOMAINS: ReadonlySet<string> = new Set(["event", "button", "input_button"]);
/** Call outcomes that count as refused (mirrors `RefusedCalls` in `hassette_wire.telemetry`). */
const REFUSED_OUTCOMES: ReadonlySet<ApiWrite["outcome"]> = new Set([
  "rejected",
  "connection_lost",
  "unresolved",
  "not_sent",
]);
const MAX_NAMED_DEVICES = 2;
const MAX_VALUE_LENGTH = 40;

export const HASSETTE_EVENTS: Record<string, string> = {
  "hassette.event.websocket_connected": "Home Assistant connected",
  "hassette.event.websocket_disconnected": "Home Assistant disconnected",
  "hassette.event.integration_command": "A button or switch was used in Home Assistant",
  "hassette.event.app_state_changed": "An app changed status",
  "hassette.event.service_status": "A service changed status",
  "hassette.event.file_watcher": "Files changed",
  "hassette.event.app_load_completed": "Apps finished loading",
};

export function isRefused(call: ApiWrite): boolean {
  return REFUSED_OUTCOMES.has(call.outcome);
}

export function isFailedRun(run: AppRun): boolean {
  return run.execution.status === "error" || run.execution.status === "timed_out";
}

function domainOf(entityId: string): string {
  return entityId.split(".")[0];
}

/** The parts of a run that say what started it. */
export type RunCause = {
  execution: Pick<AppRun["execution"], "kind" | "trigger" | "trigger_mode">;
} & Partial<Pick<AppRun, "trigger_type" | "trigger_label" | "trigger_detail">>;

/** The icon for what started a run, or the warning icon when it failed or had a call refused. */
export function runIcon(run: AppRun): IconKind {
  if (isFailedRun(run)) return "bad";
  if (run.calls.some(isRefused)) return "warn";
  return startIcon(run);
}

/** The icon for what started a run, however the run went. */
export function startIcon(run: RunCause): IconKind {
  const { execution } = run;
  if (execution.trigger_mode === "manual") return "press";
  if (execution.kind === "job") return run.trigger_type === "interval" ? "timer" : "clock";
  const trigger = execution.trigger;
  if (trigger?.topic === "hassette.event.integration_command") return "press";
  return trigger?.entity_id && PRESS_DOMAINS.has(domainOf(trigger.entity_id)) ? "press" : "event";
}

/** What set a run off. */
export function triggerSentence(run: RunCause, name: EntityName): Sentence {
  const { execution } = run;
  if (execution.trigger_mode === "manual") return ["Started by hand"];
  if (execution.kind === "job") return scheduleSentence(run.trigger_label, run.trigger_detail, name);

  const trigger = execution.trigger;
  const entityId = trigger?.entity_id;
  if (entityId) {
    const device = name(entityId);
    if (PRESS_DOMAINS.has(domainOf(entityId))) return [{ device }, " was used"];
    const before = shorten(trigger.old_value);
    const after = shorten(trigger.new_value);
    if (before !== null && after !== null && before !== after) return [{ change: `${device} ${before} → ${after}` }];
    if (after !== null) return [{ device }, ` is ${after}`];
    return [{ device }, before === null ? " changed" : " was removed"];
  }
  const topic = trigger?.topic;
  if (!topic) return ["An event arrived"];
  if (topic in HASSETTE_EVENTS) return [HASSETTE_EVENTS[topic]];
  return [{ code: topic.replace(/^hass\.event\./, "") }, " was sent"];
}

function shorten(value: string | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  return value.length > MAX_VALUE_LENGTH ? `${value.slice(0, MAX_VALUE_LENGTH)}…` : value;
}

/** A job's schedule in words, from what the job was registered with. */
export function scheduleSentence(
  label: string | null | undefined,
  detail: string | null | undefined,
  name: EntityName,
): Sentence {
  if (!detail) return ["On a schedule"];
  const seconds = /^(\d+)s$/.exec(detail);
  if (label === "every" && seconds) return [`Every ${intervalWords(Number(seconds[1]))}`];
  if (label === "after" && seconds) return [`${durationWords(Number(seconds[1]))} after it was scheduled`];
  if (label === "daily") return [`At ${twelveHour(detail)} every day`];
  if (label === "once") {
    const time = /(?:^|T)(\d{1,2}:\d{2})/.exec(detail);
    return [time ? `Once at ${twelveHour(time[1])}` : "Once"];
  }
  if (label === "cron") return cronSentence(detail);
  if (label === "entity_time") {
    // `EntityTime.trigger_detail` (scheduler/triggers.py): "<entity id>[.<attribute>] [<signed offset>s] [daily]".
    const [source, ...rest] = detail.split(" ");
    const entityId = source.split(".").slice(0, 2).join(".");
    const offset = rest.map((part) => /^([+-])(\d+)s$/.exec(part)).find((match) => match !== null);
    const lead = offset ? `${durationWords(Number(offset[2]))} ${offset[1] === "-" ? "before" : "after"}` : "At";
    return [`${lead} the time in `, { device: name(entityId) }];
  }
  return ["On the schedule ", { code: detail }];
}

const UNITS: readonly [number, string][] = [
  [86_400, "day"],
  [3600, "hour"],
  [60, "minute"],
  [1, "second"],
];

/** The largest unit that divides the duration evenly. */
function wholeUnit(seconds: number): { count: number; unit: string } {
  const [size, unit] = UNITS.find(([length]) => seconds % length === 0) ?? UNITS[UNITS.length - 1];
  return { count: seconds / size, unit };
}

export function durationWords(seconds: number): string {
  const { count, unit } = wholeUnit(seconds);
  return pluralize(count, unit);
}

function intervalWords(seconds: number): string {
  const { count, unit } = wholeUnit(seconds);
  return count === 1 ? unit : `${count} ${unit}s`;
}

/** "07:05" → "7:05 AM" */
function twelveHour(time: string): string {
  const [hour, minute] = time.split(":").map(Number);
  return `${hour % 12 || 12}:${String(minute).padStart(2, "0")} ${hour < 12 ? "AM" : "PM"}`;
}

const WEEKDAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const CRON_DAYS: Record<string, string> = {
  "*": "every day",
  "1-5": "on weekdays",
  "0,6": "on weekends",
  "6,0": "on weekends",
};

/** The common shapes of a cron expression in words; any other is shown as written. */
function cronSentence(expression: string): Sentence {
  const fields = expression.trim().split(/\s+/);
  if (fields.length === 5 && fields[2] === "*" && fields[3] === "*") {
    const [minute, hour, , , weekday] = fields;
    const step = /^\*\/(\d+)$/.exec(minute);
    if (step && hour === "*" && weekday === "*") return [`Every ${intervalWords(Number(step[1]) * 60)}`];
    const days =
      CRON_DAYS[weekday] ?? (/^[0-7]$/.test(weekday) ? `on ${WEEKDAY_NAMES[Number(weekday) % 7]}s` : undefined);
    if (days && /^\d+$/.test(minute) && /^\d+$/.test(hour)) return [`At ${twelveHour(`${hour}:${minute}`)} ${days}`];
  }
  return ["On the schedule ", { code: expression }];
}

/** The devices a call acted on. A target by area, device or label is named with its kind. */
export function callDevices(call: ApiWrite, name: EntityName): string[] {
  return Object.entries(call.target ?? {}).flatMap(([key, ids]) => {
    if (key === "entity_id") return ids.map(name);
    if (key === "helper_id") return ids;
    return ids.map((id) => `${key.replace(/_id$/, "")} ${id}`);
  });
}

function callVerb(call: ApiWrite): Sentence {
  const operation = call.operation;
  switch (call.kind) {
    case "call_service":
      return operation ? ["called ", { code: operation }] : ["called a service"];
    case "fire_event":
      return operation ? ["sent ", { code: operation }] : ["sent an event"];
    case "set_state":
      return ["set the state of"];
    case "delete_entity":
      return ["deleted"];
    case "helper_create":
      return ["created a helper"];
    case "helper_update":
      return ["changed a helper"];
    case "helper_delete":
      return ["deleted a helper"];
    default:
      return ["made a call"];
  }
}

/** Kinds whose verb runs straight into the device's name, with no "on". */
const VERB_TAKES_DEVICE: ReadonlySet<string> = new Set(["set_state", "delete_entity"]);

/**
 * What calls did, naming up to two devices and counting the rest. Repeats of the same call count once. `total` is
 * how many calls there were, which can exceed the calls listed; the unlisted ones count as "other calls" one each,
 * repeats included, since nothing is known about them.
 */
export function calledParts(calls: readonly ApiWrite[], total: number, name: EntityName): Sentence {
  if (calls.length === 0) return ["made no calls"];
  const distinct = [
    ...new Map(calls.map((call) => [`${call.kind} ${call.operation} ${JSON.stringify(call.target)}`, call])).values(),
  ];
  const [first] = distinct;
  const same = distinct.filter((call) => call.kind === first.kind && call.operation === first.operation);
  const devices = [...new Set(same.flatMap((call) => callDevices(call, name)))];
  const sentence = callVerb(first);
  if (devices.length > 0) {
    sentence.push(VERB_TAKES_DEVICE.has(first.kind) ? " " : " on ");
    const named = devices.slice(0, MAX_NAMED_DEVICES);
    const unnamed = devices.length - named.length;
    named.forEach((device, index) => {
      if (index > 0) sentence.push(unnamed > 0 ? ", " : " and ");
      sentence.push({ device });
    });
    if (unnamed > 0) sentence.push(` and ${pluralize(unnamed, "other device")}`);
  }
  const others = distinct.length - same.length + Math.max(0, total - calls.length);
  if (others > 0) sentence.push(`, plus ${pluralize(others, "other call")}`);
  return sentence;
}

/** The sentence as one plain string, for searching. */
export function sentenceText(sentence: Sentence): string {
  return sentence
    .map((piece) => {
      if (typeof piece === "string") return piece;
      if ("code" in piece) return piece.code;
      return "device" in piece ? piece.device : piece.change;
    })
    .join("");
}
