import { describe, expect, it } from "vitest";

import { createJob, createListener } from "../test/factories";
import { handlerLines, lineNotes, lineRules, lineSentence, lineStatus } from "./handler-lines";
import { type EntityName, sentenceText } from "./run-description";

const NAMES: Record<string, string> = {
  "binary_sensor.stair_motion": "Stair motion",
  "binary_sensor.rex": "Rex outside",
  "binary_sensor.milo": "Milo outside",
  "binary_sensor.luna": "Luna outside",
  "light.desk": "Desk lamp",
};
const name: EntityName = (id) => NAMES[id] ?? id;

const stateListener = (entity: string, overrides: Parameters<typeof createListener>[0] = {}) =>
  createListener({
    topic: `hass.event.state_changed.${entity}`,
    handler_method: "app.App.on_change",
    filters: [],
    human_description: `entity ${entity} and state changed`,
    ...overrides,
  });

const sentenceFor = (listeners = [stateListener("light.desk")], jobs: ReturnType<typeof createJob>[] = []) =>
  sentenceText(lineSentence(handlerLines(listeners, jobs)[0], name));

describe("handlerLines", () => {
  it("makes one line per method, in the order the file registers them", () => {
    const lines = handlerLines(
      [
        createListener({ listener_id: 1, handler_method: "a.App.second", source_location: "a.py:20" }),
        createListener({ listener_id: 2, handler_method: "a.App.first", source_location: "a.py:10" }),
        createListener({ listener_id: 3, handler_method: "a.App.second", source_location: "a.py:30" }),
      ],
      [createJob({ handler_method: "App.third", source_location: "a.py:40" })],
    );

    expect(lines.map((line) => line.name)).toEqual(["first", "second", "third"]);
    expect(lines[1].listeners).toHaveLength(2);
  });
});

describe("lineSentence", () => {
  it("puts a change filter into the verb and leaves other filters to the opened row", () => {
    const listener = stateListener("binary_sensor.stair_motion", { filters: ["→ on", "is_dark"] });

    expect(sentenceFor([listener])).toBe("When Stair motion changes to on");
  });

  it("leaves out a change that only some of the entities wait for", () => {
    const listeners = [stateListener("binary_sensor.rex", { filters: ["→ off"] }), stateListener("binary_sensor.milo")];

    expect(sentenceFor(listeners)).toBe("When Rex outside or Milo outside change");
  });

  it("leaves out a filter on whether there was a state, which no state changes to", () => {
    const listener = stateListener("light.desk", { filters: ["from present", "→ missing"] });

    expect(sentenceFor([listener])).toBe("When Desk lamp changes");
  });

  it("names two entities and counts the rest", () => {
    const listeners = [
      stateListener("binary_sensor.rex"),
      stateListener("binary_sensor.milo"),
      stateListener("binary_sensor.luna", { filters: ["is_home"] }),
    ];

    expect(sentenceFor(listeners)).toBe("When Rex outside, Milo outside or 1 other change");
  });

  it("says a wildcard covers any entity that matches it", () => {
    expect(sentenceFor([stateListener("sensor.*temperature*")])).toBe(
      "When any entity matching sensor.*temperature* changes",
    );
  });

  it.each([
    [["hass.event.guest_mode"], "When guest_mode is sent"],
    [["constructor"], "When constructor is sent"],
    [["hass.event.homeassistant_started"], "When Home Assistant starts"],
    [
      ["hassette.event.websocket_connected", "hassette.event.websocket_disconnected"],
      "When Home Assistant connects or disconnects",
    ],
    [["hassette.event.integration_command"], "When a button or switch is used in Home Assistant"],
  ])("names the event for %j", (topics, expected) => {
    const listeners = topics.map((topic) => createListener({ topic, listener_kind: "event", filters: [] }));

    expect(sentenceFor(listeners)).toBe(expected);
  });

  it("names the attribute an attribute listener watches", () => {
    const listener = stateListener("light.desk", {
      human_description: "entity light.desk and attr brightness changed",
    });

    expect(sentenceFor([listener])).toBe("When Desk lamp's brightness attribute changes");
  });

  it("names the service a call listener watches", () => {
    const listener = createListener({
      topic: "hass.event.call_service",
      listener_kind: "service call",
      human_description: "domain light and service turn_on",
      filters: [],
    });

    expect(sentenceFor([listener])).toBe("When light.turn_on is called");
  });

  it("joins a job's schedule to a listener, and words a job started by hand", () => {
    const job = createJob({
      handler_method: "app.App.on_change",
      trigger_type: "interval",
      trigger_label: "every",
      trigger_detail: "600s",
      schedule_status: "scheduled",
    });

    expect(sentenceFor([stateListener("light.desk")], [job])).toBe("When Desk lamp changes, or every 10 minutes");
    expect(sentenceFor([], [createJob({ schedule_status: "manual" })])).toBe("When started by hand");
  });
});

describe("lineRules", () => {
  it("groups the triggers that share their conditions, with the id of each named entity", () => {
    const line = handlerLines(
      [
        stateListener("binary_sensor.rex"),
        stateListener("binary_sensor.milo"),
        stateListener("light.desk", { filters: ["→ on"] }),
      ],
      [],
    )[0];

    const rules = lineRules(line, name);

    expect(rules.map((rule) => rule.triggers.map(({ words }) => sentenceText(words)))).toEqual([
      ["Rex outside changes", "Milo outside changes"],
      ["Desk lamp changes"],
    ]);
    expect(rules[1].triggers[0].entityId).toBe("light.desk");
    expect(rules[1].conditions.map(sentenceText)).toEqual(["New state is on"]);
  });

  it("reads a where list as its parts, names the field an event filter checks, and says how long a state holds", () => {
    const conditions = (overrides: Parameters<typeof createListener>[0]) =>
      lineRules(handlerLines([stateListener("light.desk", overrides)], [])[0], name)[0].conditions.map(sentenceText);

    expect(conditions({ filters: ["is_dark and is_home"] })).toEqual(["is_dark is True", "is_home is True"]);
    expect(conditions({ filters: ["value is tv_popup from get_path('payload.data.command')"] })).toEqual([
      "data.command is tv_popup",
    ]);
    expect(conditions({ filters: ["→ off"], duration: 240 })).toEqual([
      "New state is off",
      "Stays that way for 4 minutes",
    ]);
  });
});

describe("lineStatus and lineNotes", () => {
  it("adds up failures and refused calls and names the instances they're in", () => {
    const line = handlerLines(
      [
        stateListener("light.desk", { instance_name: "kitchen", failed: 1, total_invocations: 2, last_invoked_at: 50 }),
        stateListener("light.desk", { instance_name: "hall", total_invocations: 1, last_invoked_at: 80 }),
      ],
      [],
    )[0];

    expect(lineStatus(line)).toEqual({
      total: 3,
      failed: 1,
      refused: 0,
      allSkipped: false,
      lastRun: 80,
      problemInstances: ["kitchen"],
    });
  });

  it("tells a job whose every run was skipped from one that ran", () => {
    const skipped = createJob({ total_executions: 3, successful: 0, failed: 0, skipped: 3, last_executed_at: 100 });
    const ran = createJob({ total_executions: 3, successful: 1, failed: 0, skipped: 2, last_executed_at: 100 });

    expect(lineStatus(handlerLines([], [skipped])[0])).toMatchObject({ allSkipped: true, lastRun: 100 });
    expect(lineStatus(handlerLines([], [ran])[0]).allSkipped).toBe(false);
  });

  it("notes the options and skipped triggers", () => {
    const line = handlerLines([stateListener("light.desk", { debounce: 2, once: 1, suppressed_count: 3 })], [])[0];

    expect(lineNotes(line)).toEqual([
      "Waits for 2 seconds of quiet",
      "Runs once",
      "3 triggers skipped while it was already running",
    ]);
  });
});
