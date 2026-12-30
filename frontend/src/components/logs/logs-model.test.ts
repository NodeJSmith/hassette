import { describe, expect, it } from "vitest";

import { createLogCountGroup, createLogEntry } from "@/test/factories";

import {
  countListed,
  functionRole,
  HASSETTE_APP,
  isListed,
  lineText,
  type LogFilters,
  logHeadline,
  logSections,
  logsQuery,
} from "./logs-model";

const NONE: LogFilters = { app: "", handler: "", levels: [], search: "" };
const NOW = new Date(2026, 2, 15, 16, 0).getTime();
const AT = NOW / 1000 - 60;

const handlerRef = (method: string, kind: "handler" | "job" = "handler") => ({
  kind,
  id: 1,
  name: "a name",
  handler_method: method,
  instance_name: "Stair lights",
});

const groups = [
  createLogCountGroup({ level: "INFO", count: 40 }),
  createLogCountGroup({ level: "DEBUG", count: 7 }),
  createLogCountGroup({ app_key: null, author: "framework", level: "INFO", count: 11 }),
  createLogCountGroup({ app_key: null, author: "framework", level: "ERROR", count: 1 }),
  createLogCountGroup({
    level: "WARNING",
    count: 2,
    handler_method: "stairs.Lights.on_motion",
    handler_kind: "handler",
  }),
];

describe("isListed", () => {
  it("leaves out debug lines and Hassette's info lines until something is asked for", () => {
    expect(countListed(groups, NONE, {})).toBe(43);
    expect(countListed(groups, { ...NONE, levels: ["debug"] }, {})).toBe(7);
    expect(countListed(groups, { ...NONE, search: "x" }, {})).toBe(61);
    expect(countListed(groups, NONE, { everything: true })).toBe(61);
  });

  it("reads Hassette as the lines Hassette wrote", () => {
    expect(countListed(groups, { ...NONE, app: HASSETTE_APP }, {})).toBe(12);
  });

  it("matches a handler by its method name alone", () => {
    expect(isListed(groups[4], { ...NONE, handler: "on_motion" }, {})).toBe(true);
    expect(isListed(groups[0], { ...NONE, handler: "on_motion" }, {})).toBe(false);
  });
});

describe("logsQuery", () => {
  it("asks for the default view by level, and for everything once something is asked for", () => {
    expect(logsQuery(NONE, "newest", {}, [])).toMatchObject({
      level: ["INFO", "WARNING", "ERROR", "CRITICAL"],
      author: undefined,
    });
    expect(logsQuery({ ...NONE, search: "boom" }, "newest", {}, [])).toMatchObject({ level: undefined, author: "all" });
    expect(logsQuery({ ...NONE, levels: ["error"] }, "level", {}, [])).toMatchObject({
      level: ["ERROR", "CRITICAL"],
      author: "all",
      sort: "level",
    });
    expect(logsQuery({ ...NONE, app: HASSETTE_APP }, "newest", {}, [])).toMatchObject({
      app_key: undefined,
      author: "framework",
    });
    expect(logsQuery(NONE, "newest", { appKey: "stair_lights", instanceName: "one" }, [])).toMatchObject({
      app_key: "stair_lights",
      instance_name: "one",
    });
  });
});

describe("logHeadline", () => {
  const appName = (key: string | null) => key ?? "Hassette";

  it("counts errors, names where the latest came from, and mentions the warnings", () => {
    const headline = logHeadline(
      [
        createLogCountGroup({ level: "ERROR", count: 2, latest_timestamp: AT }),
        createLogCountGroup({ app_key: null, level: "CRITICAL", count: 1, latest_timestamp: AT - 100 }),
        createLogCountGroup({ level: "WARNING", count: 1 }),
      ],
      "in the last hour",
      NOW,
      appName,
    );
    expect(headline).toMatchObject({
      tone: "bad",
      title: "3 errors in the last hour.",
      latest: { lead: "The latest was", from: "stair_lights", when: "today at 3:59 PM" },
      also: "There was also 1 warning.",
      show: "error",
    });
  });

  it("counts warnings when there are no errors, naming the handler on an app's tab", () => {
    const headline = logHeadline([groups[4]], "in the last hour", NOW);
    expect(headline).toMatchObject({
      tone: "warn",
      title: "2 warnings in the last hour.",
      also: "There were no errors.",
      show: "warning",
    });
    expect(headline.latest?.from).toBe("on_motion");
  });

  it("is green with neither", () => {
    expect(logHeadline([groups[0]], "in the last hour", NOW)).toEqual({
      tone: "good",
      title: "No errors in the last hour.",
      latest: null,
      also: "No warnings either.",
      show: null,
    });
  });
});

describe("logSections", () => {
  it("splits by day when sorted by time, and by name otherwise", () => {
    const entries = [
      createLogEntry({ id: 2, timestamp: AT, app_key: "b" }),
      createLogEntry({ id: 1, timestamp: AT - 86_400, app_key: "b" }),
    ];
    const appName = (key: string | null) => key ?? "Hassette";
    expect(logSections(entries, "newest", NOW, appName).map((section) => section.heading)).toEqual([
      "Today",
      "Yesterday",
    ]);
    expect(logSections(entries, "app", NOW, appName).map((section) => section.heading)).toEqual(["b"]);
    expect(logSections(entries, "handler", NOW, appName)[0].heading).toBe("Outside a handler");
  });
});

describe("functionRole", () => {
  it("says what the function is", () => {
    expect(functionRole(createLogEntry({ handler: handlerRef("m.App.run", "job") }))).toEqual({
      role: "Scheduled job",
      name: "run",
    });
    expect(functionRole(createLogEntry({ func_name: "on_initialize" }))?.role).toBe("Startup hook");
    expect(functionRole(createLogEntry({ func_name: null }))).toBeNull();
  });
});

describe("lineText", () => {
  it("copies the call stack and traceback under the line", () => {
    const entry = createLogEntry({ message: "boom", stack: "the stack", exc_info: "the traceback" });
    expect(lineText(entry, "Stairs").split("\n").slice(1)).toEqual(["the stack", "the traceback"]);
    expect(lineText(createLogEntry({ message: "boom" }), "Stairs")).not.toContain("\n");
  });
});
