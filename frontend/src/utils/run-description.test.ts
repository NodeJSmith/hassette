import { describe, expect, it } from "vitest";

import { createApiWrite, createAppRun, createExecution } from "../test/factories";
import { calledParts, scheduleSentence, sentenceText, startIcon, triggerSentence } from "./run-description";

const NAMES: Record<string, string> = {
  "binary_sensor.stair_motion": "Stair motion",
  "light.stair_ceiling": "Stair ceiling",
  "light.hall": "Hall",
  "light.porch": "Porch",
  "light.landing": "Landing",
  "input_button.doorbell": "Doorbell",
};
const name = (id: string) => NAMES[id] ?? id;

const handlerRun = (trigger: Parameters<typeof createExecution>[1]) =>
  createAppRun({ execution: createExecution("handler", trigger) });

describe("triggerSentence", () => {
  const stateChange = (entity_id: string, old_value: string | null, new_value: string | null) =>
    handlerRun({ trigger: { topic: "hass.event.state_changed", entity_id, old_value, new_value } });

  it.each([
    ["on", "off", "Stair motion on → off"],
    [null, "on", "Stair motion is on"],
    ["on", "on", "Stair motion is on"],
    ["on", null, "Stair motion was removed"],
    [null, null, "Stair motion changed"],
  ])("describes a change from %s to %s", (before, after, expected) => {
    const run = stateChange("binary_sensor.stair_motion", before, after);
    expect(sentenceText(triggerSentence(run, name))).toBe(expected);
  });

  it("says a button was used, not its timestamp state", () => {
    const run = stateChange("input_button.doorbell", "2026-01-01T00:00:00", "2026-01-02T00:00:00");
    expect(sentenceText(triggerSentence(run, name))).toBe("Doorbell was used");
    expect(startIcon(run)).toBe("press");
  });

  it.each([
    ["hass.event.zha_event", "zha_event was sent"],
    ["constructor", "constructor was sent"],
  ])("names an event that is about no entity: %s", (topic, expected) => {
    const run = handlerRun({ trigger: { topic } });
    expect(sentenceText(triggerSentence(run, name))).toBe(expected);
  });

  it("names the attribute the handler watches, since the recorded state may not have changed", () => {
    const run = stateChange("light.hall", "on", "on");
    expect(sentenceText(triggerSentence(run, name, "brightness"))).toBe("Hall's brightness attribute changed");
  });

  it("shows an entity with no name by its id, in code", () => {
    expect(triggerSentence(stateChange("sensor.attic", null, "20"), name)).toEqual([
      { code: "sensor.attic" },
      " is 20",
    ]);
  });

  it("says a manual run was started by hand", () => {
    const run = createAppRun({ execution: createExecution("job", { trigger_mode: "manual" }) });
    expect(sentenceText(triggerSentence(run, name))).toBe("Started by hand");
    expect(startIcon(run)).toBe("press");
  });
});

describe("scheduleSentence", () => {
  it.each([
    ["every", "300s", "Every 5 minutes"],
    ["every", "60s", "Every minute"],
    ["every", "90s", "Every 90 seconds"],
    ["after", "7200s", "Once, after 2 hours"],
    ["daily", "06:30", "At 6:30 AM every day"],
    ["once", "18:00", "Once at 6:00 PM"],
    ["once", "2026-01-05T00:15:00-06:00[America/Chicago]", "Once at 12:15 AM"],
    ["cron", "30 6 * * 1-5", "At 6:30 AM on weekdays"],
    ["cron", "0 18 * * 1", "At 6:00 PM on Mondays"],
    ["cron", "*/10 * * * *", "Every 10 minutes"],
    ["cron", "0 0 1 * *", "On the schedule 0 0 1 * *"],
    ["entity_time", "light.porch -1800s daily", "30 minutes before the time in Porch"],
    ["entity_time", "light.porch", "At the time in Porch"],
    ["entity_time", "light.porch +1800s", "30 minutes after the time in Porch"],
    ["entity_time", "light.porch.next_dawn daily", "At the time in Porch's next_dawn attribute"],
  ])("puts %s %s into words", (label, detail, expected) => {
    expect(sentenceText(scheduleSentence(label, detail, name))).toBe(expected);
  });

  it("falls back when the schedule wasn't recorded", () => {
    expect(sentenceText(scheduleSentence("every", null, name))).toBe("On a schedule");
  });
});

describe("calledParts", () => {
  const call = (id: string, operation = "light.turn_off") => createApiWrite({ operation, target: { entity_id: [id] } });

  it("names the action and the entity", () => {
    expect(sentenceText(calledParts([call("light.stair_ceiling")], 1, name))).toBe(
      "called light.turn_off on Stair ceiling",
    );
  });

  it("names two entities and counts the rest, once per repeated call", () => {
    const calls = ["light.hall", "light.porch", "light.landing", "light.hall"].map((id) => call(id));
    expect(sentenceText(calledParts(calls, 4, name))).toBe("called light.turn_off on Hall, Porch and 1 other");
  });

  it("counts other actions and the calls the server left out", () => {
    const calls = [call("light.hall"), call("light.porch", "light.turn_on")];
    expect(sentenceText(calledParts(calls, 4, name))).toBe("called light.turn_off on Hall, plus 3 other calls");
  });

  it("keeps different writes to one entity apart, though neither has an operation", () => {
    const target = { entity_id: ["light.hall"] };
    const calls = [
      createApiWrite({ kind: "set_state", operation: null, target }),
      createApiWrite({ kind: "delete_entity", operation: null, target }),
    ];
    expect(sentenceText(calledParts(calls, 2, name))).toBe("set the state of Hall, plus 1 other call");
  });

  it("says a run made no calls", () => {
    expect(sentenceText(calledParts([], 0, name))).toBe("made no calls");
  });
});

describe("startIcon", () => {
  it("tells a repeating job from a timed one", () => {
    const execution = createExecution("job");
    expect(startIcon(createAppRun({ execution, trigger_type: "interval" }))).toBe("timer");
    expect(startIcon(createAppRun({ execution, trigger_type: "cron" }))).toBe("clock");
  });
});
