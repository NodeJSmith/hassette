import { describe, expect, it } from "vitest";

import { nameList } from "@/utils/format";

import { countedText, lengthText, timesText } from "./words";

describe("diagnostics words", () => {
  it("says a length of time in the two largest units", () => {
    expect([0.2, 1, 48, 180, 3599, 7500, 86_400, 100_800].map(lengthText)).toEqual([
      "less than a second",
      "1 second",
      "48 seconds",
      "3 minutes",
      "1 hour",
      "2 hours 5 minutes",
      "1 day",
      "1 day 4 hours",
    ]);
  });

  it("counts times, records and lists", () => {
    expect([1, 2, 3].map(timesText)).toEqual(["once", "twice", "3 times"]);
    expect(countedText("Runs not saved", 12)).toBe("12 runs not saved");
    expect(countedText("Restarts and status changes not saved", 1)).toBe("Restarts and status changes not saved: 1");
    expect(nameList(["a", "b", "c"])).toBe("a, b and c");
  });
});
