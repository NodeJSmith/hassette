/**
 * App Detail's handler lines: one per handler or job method, whatever it's registered on, with what triggers it in
 * plain words. Sentences are pieces, as in `run-description`.
 */

import type { JobData, ListenerData } from "@/api/endpoints";

import { durationWords, lastDotSegment, parseSourceLocation, pluralize } from "./format";
import {
  capitalized,
  type EntityName,
  entityPiece,
  KNOWN_EVENTS,
  scheduleSentence,
  type Sentence,
} from "./run-description";

/** How many entities a line names before it counts the rest. */
const MAX_NAMED_SUBJECTS = 2;
const STATE_TOPIC = "hass.event.state_changed.";
const HOME_ASSISTANT = "Home Assistant";

export interface HandlerLine {
  /** The `handler_method` the registrations share, which the timeline filters on. */
  method: string;
  name: string;
  listeners: ListenerData[];
  jobs: JobData[];
}

/** One thing that starts a handler: "**Stair motion** changes". */
export interface Trigger {
  words: Sentence;
  /** The entity's id, when the words name it by something else. */
  entityId: string | null;
}

/** The triggers that share the same conditions. */
export interface TriggerRule {
  triggers: Trigger[];
  conditions: Sentence[];
}

export interface LineStatus {
  total: number;
  failed: number;
  refused: number;
  /** It was due in the time range, and every run was skipped. */
  allSkipped: boolean;
  /** When it last ran, or was skipped, in the time range; `null` when neither. */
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
  const total = entries.reduce((sum, e) => sum + e.total, 0);
  const skipped = jobs.reduce((sum, job) => sum + job.skipped, 0);
  return {
    total,
    failed,
    refused,
    allSkipped: total > 0 && skipped === total,
    lastRun: ran.length > 0 ? Math.max(...ran) : null,
    problemInstances,
  };
}

function isManual(job: JobData): boolean {
  return job.schedule_status === "manual";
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
/** How `C.Present()` and `C.Missing()` summarize: whether there was a state at all, not a state to change to. */
const NOT_A_STATE = ["present", "missing"];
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
    return NOT_A_STATE.includes(value) ? { words } : { change: { word, value }, words };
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

const SUBJECT_KINDS = ["state", "attribute", "service", "event", "known event"] as const;
type SubjectKind = (typeof SUBJECT_KINDS)[number];

interface Watched {
  kind: SubjectKind;
  subject: Sentence;
  /** What the subject does, for one and for several: "is called", "are called". */
  verbs: readonly [string, string];
  /** Told apart by this, so the same entity watched twice is named once. */
  key: string;
  entityId: string | null;
  conditions: Condition[];
  holdSeconds: number | null;
}

/** The attribute an `on_attribute_change` listener watches, which only its full description names. */
const ATTRIBUTE_RE = /\battr (\S+) changed\b/;
const DOMAIN_RE = /\bdomain ([\w*]+)/;
const SERVICE_RE = /\bservice ([\w*]+)/;

/** The attribute a listener watches, or `null` when it watches something else. */
function watchedAttribute(listener: ListenerData): string | null {
  if (!stateEntity(listener)) return null;
  return (
    ATTRIBUTE_RE.exec(listener.human_description ?? "")?.[1] ??
    (listener.filters ?? []).map((f) => /^attr (\S+) /.exec(f)?.[1]).find((match) => match !== undefined) ??
    null
  );
}

/** The attribute each attribute listener watches, by the listener's id. */
export function watchedAttributes(lines: readonly HandlerLine[]): ReadonlyMap<number, string> {
  const listeners = lines.flatMap((line) => line.listeners);
  return new Map(
    listeners.flatMap((listener) => {
      const attribute = watchedAttribute(listener);
      return attribute === null ? [] : [[listener.listener_id, attribute]];
    }),
  );
}

function watched(listener: ListenerData, name: EntityName): Watched {
  const base = { conditions: conditionsOf(listener), holdSeconds: listener.duration ?? null, entityId: null };
  const entityId = stateEntity(listener);
  if (entityId) {
    const attribute = watchedAttribute(listener);
    const entity: Sentence = entityId.includes("*")
      ? ["any entity matching ", { code: entityId }]
      : [entityPiece(entityId, name)];
    return {
      ...base,
      kind: attribute ? "attribute" : "state",
      subject: attribute ? [...entity, "'s ", { code: attribute }, " attribute"] : entity,
      verbs: ["changes", "change"],
      entityId: name(entityId) === entityId ? null : entityId,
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
    const key = `${domain ?? ""}.${service ?? ""}`;
    return { ...base, kind: "service", subject, verbs: ["is called", "are called"], key };
  }
  const key = listener.topic;
  if (key in KNOWN_EVENTS) {
    // The words are already a whole sentence: "Home Assistant connects".
    return { ...base, kind: "known event", subject: [KNOWN_EVENTS[key].happens], verbs: ["", ""], key };
  }
  const event = key.replace(/^hass\.event\./, "");
  return { ...base, kind: "event", subject: [{ code: event }], verbs: ["is sent", "are sent"], key };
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

const withVerb = ({ subject, verbs: [verb] }: Watched): Sentence => (verb ? [...subject, ` ${verb}`] : subject);

/** " from off to on", for a change every entry waits for, or nothing. "from" reads first however it was registered. */
function changeWords(entries: readonly Watched[]): string {
  const words = entries.map(({ conditions }) =>
    (["from", "to"] as const)
      .flatMap((word) => conditions.filter((c) => c.change?.word === word))
      .map((c) => ` ${c.change?.word} ${c.change?.value}`)
      .join(""),
  );
  return words.every((other) => other === words[0]) ? words[0] : "";
}

/** "**Stair motion** changes to on", for listeners of one kind. Their other filters are left to the opened row. */
function listenerClause(entries: readonly Watched[]): Sentence {
  const distinct = [...new Map(entries.map((entry) => [entry.key, entry])).values()];
  const [first] = distinct;
  const subjects = distinct.map((entry) => entry.subject);
  if (first.kind === "known event") {
    // "Home Assistant connects or disconnects", rather than naming it twice.
    const [lead] = subjects[0];
    const sameSubject = typeof lead === "string" && lead.startsWith(HOME_ASSISTANT);
    return listSubjects(
      subjects.map(([words], index) =>
        index > 0 && sameSubject && typeof words === "string" ? [words.replace(`${HOME_ASSISTANT} `, "")] : [words],
      ),
    );
  }
  return [...listSubjects(subjects), ` ${first.verbs[distinct.length > 1 ? 1 : 0]}${changeWords(entries)}`];
}

/** What triggers a handler or job line, in one sentence. */
export function lineSentence({ listeners, jobs }: HandlerLine, name: EntityName): Sentence {
  const entries = listeners.map((listener) => watched(listener, name));
  const clauses: Sentence[] = SUBJECT_KINDS.map((kind) => entries.filter((entry) => entry.kind === kind))
    .filter((group) => group.length > 0)
    .map((group) => ["When ", ...listenerClause(group)]);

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

/** Lowercases a clause's first word, leaving a name alone. */
function lowerFirstUnlessName(clause: Sentence): Sentence {
  const [first, ...rest] = clause;
  if (typeof first !== "string") return clause;
  return [first.charAt(0).toLowerCase() + first.slice(1), ...rest];
}

/** The line's triggers, grouped by the conditions they share. */
export function lineRules({ listeners }: HandlerLine, name: EntityName): TriggerRule[] {
  const groups = new Map<string, Watched[]>();
  for (const entry of listeners.map((listener) => watched(listener, name))) {
    const key = `${entry.kind} ${entry.holdSeconds ?? ""} ${conditionsKey(entry.conditions)}`;
    groups.set(key, [...(groups.get(key) ?? []), entry]);
  }
  return [...groups.values()].map((group) => {
    const triggers = [...new Map(group.map((entry) => [entry.key, entry])).values()].map((entry) => ({
      words: capitalized(withVerb(entry)),
      entityId: entry.entityId,
    }));
    const conditions = group[0].conditions.map((c) => c.words);
    if (group[0].holdSeconds) conditions.push([`Stays that way for ${durationWords(group[0].holdSeconds)}`]);
    return { triggers, conditions };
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
