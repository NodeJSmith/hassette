/**
 * App Detail's handler lines: one per handler or job method, whatever it's registered on, with what triggers it in
 * plain words. Sentences are pieces, as in `run-description`.
 */

import type { JobData, ListenerData } from "@/api/endpoints";

import { lastDotSegment, parseSourceLocation, pluralize } from "./format";
import { durationWords } from "./format";
import {
  type EntityName,
  HASSETTE_EVENTS,
  type IconKind,
  PRESS_DOMAINS,
  scheduleSentence,
  type Sentence,
} from "./run-description";

/** How many devices a line names before it counts the rest. */
const MAX_NAMED_SUBJECTS = 2;
const STATE_TOPIC = "hass.event.state_changed.";
const INTEGRATION_COMMAND_TOPIC = "hassette.event.integration_command";

export interface HandlerLine {
  /** The `handler_method` the registrations share, which the timeline filters on. */
  method: string;
  name: string;
  listeners: ListenerData[];
  jobs: JobData[];
}

/** One set of devices or events that share the same conditions. */
export interface TriggerRule {
  heading: string;
  subjects: Sentence[];
  conditions: Sentence[];
}

export interface LineStatus {
  failed: number;
  refused: number;
  /** When it last ran in the time range; `null` when it didn't. */
  lastRun: number | null;
  /** The instances with a failure or refused call. */
  problemInstances: string[];
}

function sourceLine(location: string): number {
  return parseSourceLocation(location).line ?? Number.MAX_SAFE_INTEGER;
}

/** Where the line is first registered, in file order. */
export function firstSourceLocation({ listeners, jobs }: HandlerLine): string | undefined {
  return [...listeners, ...jobs]
    .map((entry) => entry.source_location)
    .filter(Boolean)
    .sort((a, b) => sourceLine(a) - sourceLine(b))[0];
}

/** The lines in the order the app's file registers them. */
export function handlerLines(listeners: readonly ListenerData[], jobs: readonly JobData[]): HandlerLine[] {
  const lines = new Map<string, HandlerLine>();
  const lineFor = (method: string) => {
    let line = lines.get(method);
    if (!line) {
      line = { method, name: lastDotSegment(method), listeners: [], jobs: [] };
      lines.set(method, line);
    }
    return line;
  };
  for (const listener of listeners) lineFor(listener.handler_method).listeners.push(listener);
  for (const job of jobs) lineFor(job.handler_method).jobs.push(job);
  const firstSource = (line: HandlerLine) =>
    Math.min(...[...line.listeners, ...line.jobs].map((entry) => sourceLine(entry.source_location)));
  return [...lines.values()].sort((a, b) => firstSource(a) - firstSource(b) || a.name.localeCompare(b.name));
}

export function lineStatus({ listeners, jobs }: HandlerLine): LineStatus {
  const entries = [
    ...listeners.map((l) => ({ ...l, ran: l.last_invoked_at, total: l.total_invocations })),
    ...jobs.map((j) => ({ ...j, ran: j.last_executed_at, total: j.total_executions })),
  ];
  const failed = entries.reduce((sum, e) => sum + e.failed + (e.timed_out ?? 0), 0);
  const refused = entries.reduce((sum, e) => sum + e.refused_call_count, 0);
  const ran = entries.filter((e) => e.total > 0 && e.ran !== null && e.ran !== undefined).map((e) => e.ran as number);
  const problemInstances = [
    ...new Set(
      entries.filter((e) => e.failed + (e.timed_out ?? 0) + e.refused_call_count > 0).map((e) => e.instance_name),
    ),
  ];
  return { failed, refused, lastRun: ran.length > 0 ? Math.max(...ran) : null, problemInstances };
}

function isManual(job: JobData): boolean {
  return job.schedule_status === "manual";
}

export function lineIcon(line: HandlerLine): IconKind {
  const status = lineStatus(line);
  if (status.failed > 0) return "bad";
  if (status.refused > 0) return "warn";
  const first = [...line.listeners, ...line.jobs].sort(
    (a, b) => sourceLine(a.source_location) - sourceLine(b.source_location),
  )[0];
  if ("job_id" in first) {
    if (isManual(first)) return "press";
    return first.trigger_type === "interval" ? "timer" : "clock";
  }
  if (first.topic === INTEGRATION_COMMAND_TOPIC) return "press";
  const entityId = stateEntity(first);
  return entityId && PRESS_DOMAINS.has(entityId.split(".")[0]) ? "press" : "event";
}

/** The entity a state or attribute listener watches, or `null` for any other listener. */
function stateEntity(listener: ListenerData): string | null {
  return listener.topic.startsWith(STATE_TOPIC) ? listener.topic.slice(STATE_TOPIC.length) : null;
}

/** One condition as Hassette summarizes it (`predicates/*.summarize()`), sorted into what it says about the change
 *  and what else has to hold. */
interface Condition {
  /** "to on" or "from off": part of "changes to on" rather than a condition of its own. */
  change?: { word: "from" | "to"; value: string };
  words: Sentence;
}

const CHANGE_RE = /^(?:attr \S+ )?(→|from) (.+)$/;
const EVENT_FIELD_RE = /^value is (.+) from get_path\('payload\.([\w.]+)'\)$/;
const IDENTIFIER_RE = /^[A-Za-z_]\w*$/;
/** What `changed=True` adds: "changes" already says it. */
const PLAIN_CHANGE_RE = /^(state changed|attr \S+ changed)$/;

function condition(text: string): Condition | null {
  if (PLAIN_CHANGE_RE.test(text)) return null;
  const change = CHANGE_RE.exec(text);
  if (change) {
    const word = change[1] === "from" ? "from" : "to";
    const value = change[2];
    const attribute = /^attr (\S+) /.exec(text)?.[1];
    const state = attribute ? [{ code: attribute }] : ["state"];
    const words: Sentence = word === "to" ? ["New ", ...state, ` is ${value}`] : ["Old ", ...state, ` was ${value}`];
    return { change: { word, value }, words };
  }
  const field = EVENT_FIELD_RE.exec(text);
  if (field) return { words: [{ code: field[2] }, ` is ${field[1]}`] };
  if (text.includes("<lambda>") || text === "custom condition") return { words: ["Passes a lambda"] };
  if (IDENTIFIER_RE.test(text)) return { words: [{ code: text }, " is True"] };
  return { words: [{ code: text }] };
}

/** A listener's filters, with a `where=[a, b]` list split back into its conditions when each part reads alone. */
function conditionsOf(listener: ListenerData): Condition[] {
  return (listener.filters ?? [])
    .flatMap((text) => {
      const parts = text.split(" and ");
      return parts.every((part) => CHANGE_RE.test(part) || IDENTIFIER_RE.test(part) || EVENT_FIELD_RE.test(part))
        ? parts
        : [text];
    })
    .map(condition)
    .filter((c) => c !== null);
}

type SubjectKind = "state" | "attribute" | "service" | "event";

interface Watched {
  kind: SubjectKind;
  subject: Sentence;
  /** Told apart by this, so the same device watched twice is named once. */
  key: string;
  attribute: string | null;
  conditions: Condition[];
  holdSeconds: number | null;
}

/** The attribute an `on_attribute_change` listener watches, which only its full description names. */
const ATTRIBUTE_RE = /\battr (\S+) changed\b/;
const DOMAIN_RE = /\bdomain ([\w*]+)/;
const SERVICE_RE = /\bservice ([\w*]+)/;

function watched(listener: ListenerData, name: EntityName): Watched {
  const base = { conditions: conditionsOf(listener), holdSeconds: listener.duration ?? null, attribute: null };
  const entityId = stateEntity(listener);
  if (entityId) {
    const description = listener.human_description ?? "";
    const attribute =
      ATTRIBUTE_RE.exec(description)?.[1] ??
      (listener.filters ?? []).map((f) => /^attr (\S+) /.exec(f)?.[1]).find((match) => match !== undefined) ??
      null;
    const subject: Sentence = entityId.includes("*") ? [{ code: entityId }] : [{ device: name(entityId) }];
    return {
      ...base,
      kind: attribute ? "attribute" : "state",
      attribute,
      subject,
      key: `${entityId} ${attribute ?? ""}`,
    };
  }
  if (listener.listener_kind === "service call") {
    const description = listener.human_description ?? "";
    const domain = DOMAIN_RE.exec(description)?.[1];
    const service = SERVICE_RE.exec(description)?.[1];
    let subject: Sentence = ["a service"];
    if (domain && service) subject = [{ code: `${domain}.${service}` }];
    else if (domain) subject = ["a ", { code: domain }, " service"];
    else if (service) subject = [{ code: service }];
    return { ...base, kind: "service", subject, key: `${domain ?? ""}.${service ?? ""}` };
  }
  if (listener.topic in HASSETTE_EVENTS) {
    return { ...base, kind: "event", subject: [HASSETTE_EVENTS[listener.topic]], key: listener.topic };
  }
  const event = listener.topic.replace(/^hass\.event\./, "");
  return { ...base, kind: "event", subject: [{ code: event }], key: listener.topic };
}

const conditionKey = (c: Condition) => JSON.stringify(c.words);
const conditionsKey = (conditions: readonly Condition[]) => conditions.map(conditionKey).sort().join("|");

/** "A", "A or B", "A, B or 4 others". */
function listSubjects(subjects: readonly Sentence[]): Sentence {
  if (subjects.length <= MAX_NAMED_SUBJECTS) {
    return subjects.flatMap((subject, index) => (index === 0 ? subject : [" or ", ...subject]));
  }
  const rest = subjects.length - MAX_NAMED_SUBJECTS;
  const named = subjects.slice(0, MAX_NAMED_SUBJECTS);
  return [
    ...named.flatMap((subject, index) => (index === 0 ? subject : [", ", ...subject])),
    ` or ${pluralize(rest, "other")}`,
  ];
}

/** "When **Stair motion** changes to on and `is_dark` is True", for listeners of one kind. */
function listenerClause(entries: readonly Watched[]): Sentence {
  const subjects = [...new Map(entries.map((entry) => [entry.key, entry])).values()];
  const [first] = subjects;
  const many = subjects.length > 1;
  let sentence: Sentence;
  if (first.kind === "attribute" && !many) {
    sentence = [...first.subject, "'s ", { code: first.attribute ?? "" }, " changes"];
  } else if (first.kind === "attribute") {
    const named = subjects.map((s): Sentence => [...s.subject, "'s ", { code: s.attribute ?? "" }]);
    sentence = [...listSubjects(named), " change"];
  } else if (first.kind === "state") {
    sentence = [...listSubjects(subjects.map((s) => s.subject)), many ? " change" : " changes"];
  } else if (first.kind === "service") {
    sentence = [...listSubjects(subjects.map((s) => s.subject)), many ? " are called" : " is called"];
  } else if (first.key in HASSETTE_EVENTS) {
    // A Hassette event's words are already a whole sentence ("Home Assistant connected").
    sentence = listSubjects(subjects.map((s) => s.subject));
  } else {
    sentence = [...listSubjects(subjects.map((s) => s.subject)), many ? " are sent" : " is sent"];
  }

  const shared = entries.every(
    (entry) =>
      entry.holdSeconds === entries[0].holdSeconds &&
      conditionsKey(entry.conditions) === conditionsKey(entries[0].conditions),
  );
  if (!shared) return [...sentence, " (some have filters)"];

  const { conditions, holdSeconds } = entries[0];
  const changes = conditions.filter((c) => c.change);
  // "from" reads before "to" however they were registered.
  for (const word of ["from", "to"] as const) {
    for (const c of changes.filter((change) => change.change?.word === word)) {
      sentence.push(` ${word} ${c.change?.value}`);
    }
  }
  const rest = conditions.filter((c) => !c.change);
  if (rest.length === 1) sentence.push(" and ", ...rest[0].words);
  if (rest.length > 1) sentence.push(` and ${rest.length} filters pass`);
  if (holdSeconds) sentence.push(` and stays that way for ${durationWords(holdSeconds)}`);
  return sentence;
}

/** What triggers a handler or job line, in one sentence. */
export function lineSentence({ listeners, jobs }: HandlerLine, name: EntityName): Sentence {
  const clauses: Sentence[] = [];
  const entries = listeners.map((listener) => watched(listener, name));
  const isHassette = (entry: Watched) => entry.key in HASSETTE_EVENTS;
  const groups = [
    entries.filter((entry) => entry.kind === "state"),
    entries.filter((entry) => entry.kind === "attribute"),
    entries.filter((entry) => entry.kind === "service"),
    entries.filter((entry) => entry.kind === "event" && !isHassette(entry)),
    entries.filter(isHassette),
  ];
  for (const group of groups) {
    if (group.length === 0) continue;
    const clause = listenerClause(group);
    clauses.push(["When ", ...(isHassette(group[0]) ? lowerFirstUnlessName(clause) : clause)]);
  }

  const manual = jobs.filter(isManual);
  const scheduled = jobs.filter((job) => !isManual(job));
  const schedules = [
    ...new Map(
      scheduled
        .map((job) => scheduleSentence(job.trigger_label, job.trigger_detail, name))
        .map((sentence) => [JSON.stringify(sentence), sentence]),
    ).values(),
  ];
  if (schedules.length > MAX_NAMED_SUBJECTS) clauses.push([`On ${schedules.length} schedules`]);
  else clauses.push(...schedules);
  if (manual.length > 0) {
    clauses.push([
      manual.length > 1 ? `When you start one of its ${manual.length} jobs by hand` : "When you start it by hand",
    ]);
  }

  return clauses.flatMap((clause, index) => (index === 0 ? clause : [", or ", ...lowerFirstUnlessName(clause)]));
}

/** Lowercases a clause's first word, leaving a device's or code's own name alone. */
function lowerFirstUnlessName(clause: Sentence): Sentence {
  const [first, ...rest] = clause;
  if (typeof first !== "string" || first.startsWith("Home Assistant")) return clause;
  return [first.charAt(0).toLowerCase() + first.slice(1), ...rest];
}

const RULE_HEADINGS: Record<SubjectKind, [string, string]> = {
  state: ["Changes to", "Any of these changes"],
  attribute: ["Changes to", "Any of these changes"],
  service: ["Call to", "A call to any of these"],
  event: ["Event", "Any of these events"],
};

/** The line's devices and events, grouped by the conditions they share. */
export function lineRules({ listeners }: HandlerLine, name: EntityName): TriggerRule[] {
  const groups = new Map<string, Watched[]>();
  for (const entry of listeners.map((listener) => watched(listener, name))) {
    const key = `${entry.kind} ${entry.holdSeconds ?? ""} ${conditionsKey(entry.conditions)}`;
    groups.set(key, [...(groups.get(key) ?? []), entry]);
  }
  return [...groups.values()].map((group) => {
    const subjects = [...new Map(group.map((entry) => [entry.key, entry])).values()].map((entry) =>
      entry.attribute ? [...entry.subject, "'s ", { code: entry.attribute }] : entry.subject,
    );
    const [one, several] = RULE_HEADINGS[group[0].kind];
    const conditions = group[0].conditions.map((c) => c.words);
    if (group[0].holdSeconds) conditions.push([`Stays that way for ${durationWords(group[0].holdSeconds)}`]);
    return { heading: subjects.length > 1 ? several : one, subjects, conditions };
  });
}

/** What the registration's options do beyond the trigger, and what was skipped because of them. */
export function lineNotes({ listeners, jobs }: HandlerLine): string[] {
  const notes = new Set<string>();
  for (const listener of listeners) {
    if (listener.debounce) notes.add(`Waits for ${durationWords(listener.debounce)} of quiet`);
    if (listener.throttle) notes.add(`Runs at most once every ${durationWords(listener.throttle)}`);
    if (listener.once) notes.add("Runs once");
    if (listener.immediate) notes.add("Also checks when it starts");
  }
  const sum = (values: number[]) => values.reduce((total, value) => total + value, 0);
  const entries = [...listeners, ...jobs];
  const busy = sum(entries.map((e) => (e.suppressed_count ?? 0) + (e.dropped_count ?? 0)));
  if (busy > 0) notes.add(`${pluralize(busy, "trigger")} skipped while it was already running`);
  const full = sum(listeners.map((l) => l.backpressure_dropped_count ?? 0));
  if (full > 0) notes.add(`${pluralize(full, "event")} dropped while Hassette was full`);
  return [...notes];
}
