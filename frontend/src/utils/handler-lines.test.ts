import { describe, expect, it } from "vitest";

import { createJob, createListener } from "../test/factories";
import { handlerLines, lineIcon, lineNotes, lineRules, lineSentence, lineStatus } from "./handler-lines";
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
  it("puts a change filter into the verb and names a predicate as true", () => {
    const listener = stateListener("binary_sensor.stair_motion", { filters: ["→ on", "is_dark"] });

    expect(sentenceFor([listener])).toBe("When Stair motion changes to on and is_dark is True");
  });

  it("says how long the state has to hold", () => {
    const listener = stateListener("binary_sensor.stair_motion", { filters: ["→ off"], duration: 240 });

    expect(sentenceFor([listener])).toBe("When Stair motion changes to off and stays that way for 4 minutes");
  });

  it("names two devices and counts the rest, saying when only some are filtered", () => {
    const listeners = [
      stateListener("binary_sensor.rex"),
      stateListener("binary_sensor.milo"),
      stateListener("binary_sensor.luna", { filters: ["is_home"] }),
    ];

    expect(sentenceFor(listeners)).toBe("When Rex outside, Milo outside or 1 other change (some have filters)");
  });

  it("counts several shared filters, and reads a where list as its parts", () => {
    const listener = stateListener("light.desk", { filters: ["is_dark and is_home"] });

    expect(sentenceFor([listener])).toBe("When Desk lamp changes and 2 filters pass");
  });

  it("names the field an event filter checks", () => {
    const listener = createListener({
      topic: "hass.event.integration_command",
      listener_kind: "event",
      filters: ["value is tv_popup from get_path('payload.data.command')"],
    });

    expect(sentenceFor([listener])).toBe("When integration_command is sent and data.command is tv_popup");
  });

  it("names the attribute an attribute listener watches", () => {
    const listener = stateListener("light.desk", {
      human_description: "entity light.desk and attr brightness changed",
    });

    expect(sentenceFor([listener])).toBe("When Desk lamp's brightness changes");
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
    expect(sentenceFor([], [createJob({ schedule_status: "manual" })])).toBe("When you start it by hand");
  });
});

describe("lineRules", () => {
  it("groups devices that share their conditions", () => {
    const line = handlerLines(
      [
        stateListener("binary_sensor.rex"),
        stateListener("binary_sensor.milo"),
        stateListener("light.desk", { filters: ["→ on"] }),
      ],
      [],
    )[0];

    const rules = lineRules(line, name);

    expect(rules.map((rule) => rule.heading)).toEqual(["Any of these changes", "Changes to"]);
    expect(rules[1].conditions.map(sentenceText)).toEqual(["New state is on"]);
  });
});

describe("lineStatus and lineIcon", () => {
  it("adds up failures and refused calls and names the instances they're in", () => {
    const line = handlerLines(
      [
        stateListener("light.desk", { instance_name: "kitchen", failed: 1, total_invocations: 2, last_invoked_at: 50 }),
        stateListener("light.desk", { instance_name: "hall", total_invocations: 1, last_invoked_at: 80 }),
      ],
      [],
    )[0];

    expect(lineStatus(line)).toEqual({ failed: 1, refused: 0, lastRun: 80, problemInstances: ["kitchen"] });
    expect(lineIcon(line)).toBe("bad");
  });

  it("takes the icon of what starts it", () => {
    const icon = (entity: string) => lineIcon(handlerLines([stateListener(entity)], [])[0]);

    expect(icon("light.desk")).toBe("event");
    expect(icon("button.doorbell")).toBe("press");
    expect(lineIcon(handlerLines([], [createJob({ trigger_type: "interval" })])[0])).toBe("timer");
    expect(lineIcon(handlerLines([], [createJob({ schedule_status: "manual" })])[0])).toBe("press");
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
