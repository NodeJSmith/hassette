/**
 * Puts a recorded run into words: what triggered it, what it called, and which icon stands for it. Sentences are
 * returned as pieces, because an entity, a name from code and plain words are each styled differently.
 */

import type { ApiWrite, AppRun } from "@/api/endpoints";

import { durationWords, pluralize, wholeUnit } from "./format";

/** A piece of a sentence: plain words, a name from code, an entity's name, or the state change that triggered a run. */
export type SentencePiece = string | { code: string } | { entity: string } | { change: string };
export type Sentence = SentencePiece[];

/** An entity's friendly name, or its id when it has none. */
export type EntityName = (entityId: string) => string;

export type IconKind = "event" | "press" | "clock" | "timer" | "none" | "warn";

/** Entity domains whose change means someone pressed or used something. Their state is only a timestamp. */
export const PRESS_DOMAINS: ReadonlySet<string> = new Set(["event", "button", "input_button"]);
/** Call outcomes that count as refused (mirrors `RefusedCalls` in `hassette_wire.telemetry`). */
const REFUSED_OUTCOMES: ReadonlySet<ApiWrite["outcome"]> = new Set([
  "rejected",
  "connection_lost",
  "unresolved",
  "not_sent",
]);
const MAX_NAMED_TARGETS = 2;
const MAX_VALUE_LENGTH = 40;

/** Events with words of their own: `happens` for what a handler waits for, `happened` for what started a run. */
export const KNOWN_EVENTS: ReadonlyMap<string, { happens: string; happened: string }> = new Map(
  Object.entries({
    "hass.event.homeassistant_started": { happens: "Home Assistant starts", happened: "Home Assistant started" },
    "hassette.event.websocket_connected": { happens: "Home Assistant connects", happened: "Home Assistant connected" },
    "hassette.event.websocket_disconnected": {
      happens: "Home Assistant disconnects",
      happened: "Home Assistant disconnected",
    },
    "hassette.event.integration_command": {
      happens: "a button or switch is used in Home Assistant",
      happened: "A button or switch was used in Home Assistant",
    },
    "hassette.event.app_state_changed": { happens: "an app changes status", happened: "An app changed status" },
    "hassette.event.service_status": { happens: "a service changes status", happened: "A service changed status" },
    "hassette.event.file_watcher": { happens: "files change", happened: "Files changed" },
    "hassette.event.app_load_completed": {
      happens: "apps are loaded, started or stopped",
      happened: "Apps were loaded, started or stopped",
    },
  }),
);

/** An entity by its friendly name, or by its id in code when it has none. */
export function entityPiece(entityId: string, name: EntityName): SentencePiece {
  const entity = name(entityId);
  return entity === entityId ? { code: entityId } : { entity };
}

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

/** The icon for what started a run, however the run went. */
export function startIcon(run: RunCause): IconKind {
  const { execution } = run;
  if (execution.trigger_mode === "manual") return "press";
  if (execution.kind === "job") return run.trigger_type === "interval" ? "timer" : "clock";
  const trigger = execution.trigger;
  if (trigger?.topic === "hassette.event.integration_command") return "press";
  return trigger?.entity_id && PRESS_DOMAINS.has(domainOf(trigger.entity_id)) ? "press" : "event";
}

/**
 * What set a run off.
 *
 * @param attribute The attribute its handler watches, if it watches one. A run records only the entity's state, which
 *   may not have changed, so the sentence names the attribute instead.
 */
export function triggerSentence(run: RunCause, name: EntityName, attribute: string | null = null): Sentence {
  const { execution } = run;
  if (execution.trigger_mode === "manual") return ["Started by hand"];
  if (execution.kind === "job") return scheduleSentence(run.trigger_label, run.trigger_detail, name);

  const trigger = execution.trigger;
  const entityId = trigger?.entity_id;
  if (entityId) {
    const entity = entityPiece(entityId, name);
    if (attribute) return [entity, "'s ", { code: attribute }, " attribute changed"];
    if (PRESS_DOMAINS.has(domainOf(entityId))) return [entity, " was used"];
    const before = shorten(trigger.old_value);
    const after = shorten(trigger.new_value);
    if (before !== null && after !== null && before !== after)
      return [{ change: `${name(entityId)} ${before} → ${after}` }];
    if (after !== null) return [entity, ` is ${after}`];
    return [entity, before === null ? " changed" : " was removed"];
  }
  const topic = trigger?.topic;
  if (!topic) return ["An event arrived"];
  const known = KNOWN_EVENTS.get(topic);
  if (known) return [known.happened];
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
  if (label === "after" && seconds) return [`Once, after ${durationWords(Number(seconds[1]))}`];
  if (label === "daily") return [`At ${twelveHour(detail)} every day`];
  if (label === "once") {
    const time = /(?:^|T)(\d{1,2}:\d{2})/.exec(detail);
    return [time ? `Once at ${twelveHour(time[1])}` : "Once"];
  }
  if (label === "cron") return cronSentence(detail);
  if (label === "entity_time") {
    // `EntityTime.trigger_detail` (scheduler/triggers.py): "<entity id>[.<attribute>] [<signed offset>s] [daily]".
    const [source, ...rest] = detail.split(" ");
    const [domain, object, attribute] = source.split(".");
    const offset = rest.map((part) => /^([+-])(\d+)s$/.exec(part)).find((match) => match !== null);
    const lead = offset ? `${durationWords(Number(offset[2]))} ${offset[1] === "-" ? "before" : "after"}` : "At";
    const sentence: Sentence = [`${lead} the time in `, entityPiece(`${domain}.${object}`, name)];
    return attribute ? [...sentence, "'s ", { code: attribute }, " attribute"] : sentence;
  }
  return ["On the schedule ", { code: detail }];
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

/** What a call acted on. A target by area, device or label is named with its kind. */
export function callTargets(call: ApiWrite, name: EntityName): string[] {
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

/** Kinds whose verb runs straight into the entity's name, with no "on". */
const VERB_TAKES_TARGET: ReadonlySet<string> = new Set(["set_state", "delete_entity"]);

/**
 * What calls did, naming up to two entities and counting the rest. Repeats of the same call count once. `total` is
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
  const targets = [...new Set(same.flatMap((call) => callTargets(call, name)))];
  const sentence = callVerb(first);
  if (targets.length > 0) {
    sentence.push(VERB_TAKES_TARGET.has(first.kind) ? " " : " on ");
    const named = targets.slice(0, MAX_NAMED_TARGETS);
    const unnamed = targets.length - named.length;
    named.forEach((entity, index) => {
      if (index > 0) sentence.push(unnamed > 0 ? ", " : " and ");
      sentence.push({ entity });
    });
    if (unnamed > 0) sentence.push(` and ${pluralize(unnamed, "other")}`);
  }
  const others = distinct.length - same.length + Math.max(0, total - calls.length);
  if (others > 0) sentence.push(`, plus ${pluralize(others, "other call")}`);
  return sentence;
}

/** The sentence with its first word capitalized, unless it starts with a name. */
export function capitalized([first, ...rest]: Sentence): Sentence {
  return typeof first === "string" ? [first.charAt(0).toUpperCase() + first.slice(1), ...rest] : [first, ...rest];
}

/** The sentence as one plain string, for searching. */
export function sentenceText(sentence: Sentence): string {
  return sentence
    .map((piece) => {
      if (typeof piece === "string") return piece;
      if ("code" in piece) return piece.code;
      return "entity" in piece ? piece.entity : piece.change;
    })
    .join("");
}
